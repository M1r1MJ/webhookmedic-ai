"""WebhookMedic AI - Fase 1.

  tienda simulada --(HMAC)--> POST /webhook/{source} --> DynamoDB (Events) --> SQS --> worker --> ERP simulado
                                                                                 |        |
                                                                                DLQ   reglas -> Nova Lite (caché DynamoDB)
  GET /events, GET /events/{id}, POST /events/{id}/replay  (API key + plan de uso)

Fase 2 (página del operador):
  POST /simulate, GET|PUT /erp-mode  -> LabFn (invoca la tienda y cambia el modo del ERP)
  Key de demo con su propio plan de uso (20,000 llamadas/día, 2 rps), distinta de la key de operador.
  CORS solo para un origen: el contexto "web_origin" de cdk.json (en el paso 3, el dominio de CloudFront).

Secreto HMAC: SSM SecureString /webhookmedic/hmac-secret (se crea fuera de CloudFormation,
con scripts/create_hmac_secret.py, porque CloudFormation no puede crear SecureString).
"""
from pathlib import Path

from aws_cdk import (
    CfnOutput,
    Duration,
    RemovalPolicy,
    Stack,
    aws_apigateway as apigw,
    aws_dynamodb as dynamodb,
    aws_iam as iam,
    aws_lambda as lambda_,
    aws_lambda_event_sources as sources,
    aws_logs as logs,
    aws_sqs as sqs,
    aws_ssm as ssm,
)
from constructs import Construct

MODEL_ID = "amazon.nova-lite-v1:0"
HMAC_PARAM = "/webhookmedic/hmac-secret"
ERP_CONFIG_PARAM = "/webhookmedic/erp-config"
MAX_RECEIVES = 3
LAMBDA_SRC = str(Path(__file__).resolve().parent.parent / "lambda_src")


class WebhookMedicStack(Stack):
    def __init__(self, scope: Construct, construct_id: str, **kwargs) -> None:
        super().__init__(scope, construct_id, **kwargs)

        # Único origen web autorizado para CORS (sin comodines).
        web_origin = self.node.try_get_context("web_origin") or ""
        if web_origin == "*" or (web_origin and not web_origin.startswith(("https://", "http://127.0.0.1:", "http://localhost:"))):
            raise ValueError("web_origin debe ser un solo origen https:// (o localhost para pruebas), nunca '*'")

        # ------------------------------------------------------------------ #
        # Datos
        # ------------------------------------------------------------------ #
        events = dynamodb.TableV2(
            self, "Events",
            partition_key=dynamodb.Attribute(name="id", type=dynamodb.AttributeType.STRING),
            billing=dynamodb.Billing.on_demand(),
            time_to_live_attribute="expires_at",
            removal_policy=RemovalPolicy.DESTROY,
            global_secondary_indexes=[dynamodb.GlobalSecondaryIndexPropsV2(
                index_name="by_time",
                partition_key=dynamodb.Attribute(name="entity", type=dynamodb.AttributeType.STRING),
                sort_key=dynamodb.Attribute(name="received_at", type=dynamodb.AttributeType.NUMBER),
                projection_type=dynamodb.ProjectionType.INCLUDE,
                non_key_attributes=["source", "status", "attempts", "replays",
                                    "diagnosis_category", "updated_at"],
            )],
        )

        cache = dynamodb.TableV2(
            self, "DiagnosisCache",
            partition_key=dynamodb.Attribute(name="cache_key", type=dynamodb.AttributeType.STRING),
            billing=dynamodb.Billing.on_demand(),
            time_to_live_attribute="expires_at",
            removal_policy=RemovalPolicy.DESTROY,
        )

        dlq = sqs.Queue(
            self, "EventsDLQ",
            retention_period=Duration.days(14),
            encryption=sqs.QueueEncryption.SQS_MANAGED,
            enforce_ssl=True,
        )
        queue = sqs.Queue(
            self, "EventsQueue",
            visibility_timeout=Duration.seconds(180),  # 6x el timeout del worker
            retention_period=Duration.days(4),
            encryption=sqs.QueueEncryption.SQS_MANAGED,
            enforce_ssl=True,
            dead_letter_queue=sqs.DeadLetterQueue(queue=dlq, max_receive_count=MAX_RECEIVES),
        )

        erp_config = ssm.StringParameter(
            self, "ErpConfig",
            parameter_name=ERP_CONFIG_PARAM,
            string_value='{"mode": "ok", "failure_rate": 0.3}',
            description="Modo de falla del ERP simulado (no es secreto)",
        )

        hmac_param_arn = self.format_arn(
            service="ssm", resource="parameter", resource_name=HMAC_PARAM.lstrip("/"))

        # ------------------------------------------------------------------ #
        # Lambdas (un solo paquete de código, un handler por función)
        # ------------------------------------------------------------------ #
        code = lambda_.Code.from_asset(LAMBDA_SRC, exclude=["__pycache__", "**/__pycache__"])

        def fn(name: str, handler: str, timeout: int, env: dict, memory: int = 256) -> lambda_.Function:
            log_group = logs.LogGroup(self, f"{name}Logs", retention=logs.RetentionDays.ONE_WEEK,
                                      removal_policy=RemovalPolicy.DESTROY)
            # Rol propio, sin AWSLambdaBasicExecutionRole (que da logs:* sobre Resource "*"):
            # solo puede escribir en su propio log group.
            role = iam.Role(self, f"{name}Role",
                            assumed_by=iam.ServicePrincipal("lambda.amazonaws.com"))
            role.add_to_policy(iam.PolicyStatement(
                actions=["logs:CreateLogStream", "logs:PutLogEvents"],
                resources=[log_group.log_group_arn],  # arn:...:log-group:<nombre>:*  (streams del grupo)
            ))
            return lambda_.Function(
                self, name,
                runtime=lambda_.Runtime.PYTHON_3_13,
                architecture=lambda_.Architecture.ARM_64,
                handler=handler,
                code=code,
                memory_size=memory,
                timeout=Duration.seconds(timeout),
                log_group=log_group,
                role=role,
                environment=env,
            )

        erp_fn = fn("ErpFn", "erp.handler", 15, {"ERP_CONFIG_PARAM": ERP_CONFIG_PARAM,
                                                  "TIMEOUT_SLEEP_S": "12"}, memory=128)
        erp_fn.add_to_role_policy(iam.PolicyStatement(
            actions=["ssm:GetParameter"], resources=[erp_config.parameter_arn]))

        api_fn = fn("ApiFn", "api.handler", 10, {
            "EVENTS_TABLE": events.table_name,
            "QUEUE_URL": queue.queue_url,
            "HMAC_PARAM": HMAC_PARAM,
            "EVENT_TTL_DAYS": "30",
            "MAX_BODY_BYTES": "65536",
            "ALLOWED_ORIGIN": web_origin,
        })
        api_fn.add_to_role_policy(iam.PolicyStatement(
            actions=["dynamodb:PutItem", "dynamodb:GetItem", "dynamodb:UpdateItem"],
            resources=[events.table_arn]))
        api_fn.add_to_role_policy(iam.PolicyStatement(
            actions=["dynamodb:Query"], resources=[f"{events.table_arn}/index/by_time"]))
        queue.grant_send_messages(api_fn)

        worker_fn = fn("WorkerFn", "worker.handler", 30, {
            "EVENTS_TABLE": events.table_name,
            "CACHE_TABLE": cache.table_name,
            "QUEUE_URL": queue.queue_url,
            "ERP_FUNCTION": erp_fn.function_name,
            "ERP_TIMEOUT_S": "8",
            "MAX_RECEIVES": str(MAX_RECEIVES),
            "MODEL_ID": MODEL_ID,
            "MAX_OUTPUT_TOKENS": "700",
            "CACHE_TTL_DAYS": "7",
            "NOVA_ENABLED": "true",
        })
        worker_fn.add_to_role_policy(iam.PolicyStatement(
            actions=["dynamodb:GetItem", "dynamodb:UpdateItem"], resources=[events.table_arn]))
        worker_fn.add_to_role_policy(iam.PolicyStatement(
            actions=["dynamodb:GetItem", "dynamodb:PutItem"], resources=[cache.table_arn]))
        worker_fn.add_to_role_policy(iam.PolicyStatement(
            actions=["lambda:InvokeFunction"], resources=[erp_fn.function_arn]))  # sin ":*"
        # Permiso mínimo de Bedrock: solo el ARN de Nova Lite en us-east-2 (Converse usa bedrock:InvokeModel).
        worker_fn.add_to_role_policy(iam.PolicyStatement(
            actions=["bedrock:InvokeModel"],
            resources=[f"arn:aws:bedrock:{self.region}::foundation-model/{MODEL_ID}"],
        ))
        worker_fn.add_event_source(sources.SqsEventSource(
            queue, batch_size=5, report_batch_item_failures=True, max_concurrency=2))
        # ChangeMessageVisibility (backoff) ya viene en el permiso de consumo que da SqsEventSource.

        # ------------------------------------------------------------------ #
        # API REST
        # ------------------------------------------------------------------ #
        api = apigw.RestApi(
            self, "Api",
            rest_api_name="webhookmedic-api",
            cloud_watch_role=False,
            deploy_options=apigw.StageOptions(
                stage_name="v1",
                throttling_rate_limit=10,
                throttling_burst_limit=20,
            ),
        )
        integration = apigw.LambdaIntegration(api_fn, allow_test_invoke=False)

        # CORS solo en las rutas que usa la página y solo para web_origin. El webhook no lleva CORS.
        cors = apigw.CorsOptions(
            allow_origins=[web_origin],
            allow_methods=["GET", "POST", "PUT", "OPTIONS"],
            allow_headers=["Content-Type", "X-Api-Key"],
            max_age=Duration.hours(1),
        ) if web_origin else None

        webhook = api.root.add_resource("webhook").add_resource("{source}")
        webhook.add_method("POST", integration)  # sin API key: se autentica con HMAC

        ev = api.root.add_resource("events", default_cors_preflight_options=cors)
        ev.add_method("GET", integration, api_key_required=True)
        ev_id = ev.add_resource("{id}")
        ev_id.add_method("GET", integration, api_key_required=True)
        ev_id.add_resource("replay").add_method("POST", integration, api_key_required=True)

        if web_origin:
            # Errores de API Gateway (403 sin key, 429 por cuota...) también con CORS,
            # para que la página pueda leerlos y mostrar un mensaje claro.
            for rtype in (apigw.ResponseType.DEFAULT_4_XX, apigw.ResponseType.DEFAULT_5_XX):
                api.add_gateway_response(
                    f"Cors{rtype.response_type}", type=rtype,
                    response_headers={"Access-Control-Allow-Origin": f"'{web_origin}'", "Vary": "'Origin'"})

        key = api.add_api_key("OperatorKey", api_key_name="webhookmedic-operator-key")
        plan = api.add_usage_plan(
            "OperatorPlan",
            name="webhookmedic-operator-plan",
            throttle=apigw.ThrottleSettings(rate_limit=5, burst_limit=10),
            quota=apigw.QuotaSettings(limit=1000, period=apigw.Period.DAY),
        )
        plan.add_api_key(key)
        plan.add_api_stage(stage=api.deployment_stage)

        # Key de demo para la página pública: plan propio, separado del del operador.
        # Su valor no se guarda en el repo; scripts/write_web_config.py lo escribe en web/config.js
        # (ignorado por git) al publicar.
        demo_key = api.add_api_key("DemoKey", api_key_name="webhookmedic-demo-key")
        demo_plan = api.add_usage_plan(
            "DemoPlan",
            name="webhookmedic-demo-plan",
            throttle=apigw.ThrottleSettings(rate_limit=2, burst_limit=5),
            quota=apigw.QuotaSettings(limit=20000, period=apigw.Period.DAY),
        )
        demo_plan.add_api_key(demo_key)
        demo_plan.add_api_stage(stage=api.deployment_stage)

        # ------------------------------------------------------------------ #
        # Tienda simulada (se invoca a mano, no está en la API)
        # ------------------------------------------------------------------ #
        # La URL se arma con el id del RestApi (no con el Stage) para no crear un ciclo:
        # Stage -> métodos -> LabFn -> StoreFn -> Stage.
        store_fn = fn("StoreFn", "store.handler", 60, {
            "API_URL": f"https://{api.rest_api_id}.execute-api.{self.region}.{self.url_suffix}/v1/",
            "HMAC_PARAM": HMAC_PARAM,
        }, memory=128)

        # ------------------------------------------------------------------ #
        # Consultorio de pruebas: POST /simulate, GET|PUT /erp-mode
        # ------------------------------------------------------------------ #
        lab_fn = fn("LabFn", "lab.handler", 29, {
            "STORE_FUNCTION": store_fn.function_name,
            "ERP_CONFIG_PARAM": ERP_CONFIG_PARAM,
            "ALLOWED_ORIGIN": web_origin,
        }, memory=128)
        lab_fn.add_to_role_policy(iam.PolicyStatement(
            actions=["lambda:InvokeFunction"], resources=[store_fn.function_arn]))  # sin ":*"
        lab_fn.add_to_role_policy(iam.PolicyStatement(
            actions=["ssm:GetParameter", "ssm:PutParameter"], resources=[erp_config.parameter_arn]))
        lab_integration = apigw.LambdaIntegration(lab_fn, allow_test_invoke=False)
        api.root.add_resource("simulate", default_cors_preflight_options=cors).add_method(
            "POST", lab_integration, api_key_required=True)
        erp_mode = api.root.add_resource("erp-mode", default_cors_preflight_options=cors)
        erp_mode.add_method("GET", lab_integration, api_key_required=True)
        erp_mode.add_method("PUT", lab_integration, api_key_required=True)

        # Lectura del secreto HMAC (SecureString con la llave administrada aws/ssm).
        for f in (api_fn, store_fn):
            f.add_to_role_policy(iam.PolicyStatement(
                actions=["ssm:GetParameter"], resources=[hmac_param_arn]))

        # ------------------------------------------------------------------ #
        # Salidas
        # ------------------------------------------------------------------ #
        CfnOutput(self, "ApiUrl", value=api.url)
        CfnOutput(self, "OperatorApiKeyId", value=key.key_id,
                  description="aws apigateway get-api-key --api-key <id> --include-value")
        CfnOutput(self, "DemoApiKeyId", value=demo_key.key_id,
                  description="Key de demo (20,000/día). Su valor solo va a web/config.js, ignorado por git")
        CfnOutput(self, "WebOrigin", value=web_origin or "(sin CORS)")
        CfnOutput(self, "StoreFunctionName", value=store_fn.function_name)
        CfnOutput(self, "ErpConfigParam", value=ERP_CONFIG_PARAM)
        CfnOutput(self, "EventsQueueUrl", value=queue.queue_url)
        CfnOutput(self, "DlqUrl", value=dlq.queue_url)
        CfnOutput(self, "EventsTable", value=events.table_name)
