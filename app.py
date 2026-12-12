#!/usr/bin/env python3
import os

import aws_cdk as cdk

from infra.stack import WebhookMedicStack

app = cdk.App()

# La cuenta sale del perfil activo (AWS_PROFILE=mi-perfil). La región está fija:
# el proyecto solo puede crear recursos en us-east-2.
WebhookMedicStack(
    app,
    "WebhookMedicStack",
    env=cdk.Environment(account=os.environ.get("CDK_DEFAULT_ACCOUNT"), region="us-east-2"),
    description="WebhookMedic AI - Fase 1: diagnostico de webhooks con Amazon Nova Lite",
)

cdk.Tags.of(app).add("project", "webhookmedic-ai")
cdk.Tags.of(app).add("phase", "1")

app.synth()
