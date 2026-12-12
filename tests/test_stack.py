"""Pruebas del template de CloudFormation (sin desplegar): web privada, CORS, cuota de demo, IAM."""
import json

import aws_cdk as cdk
import pytest
from aws_cdk.assertions import Match, Template

from infra.stack import WebhookMedicStack


@pytest.fixture(scope="module")
def tpl() -> Template:
    app = cdk.App()
    stack = WebhookMedicStack(app, "T", env=cdk.Environment(region="us-east-2"))
    return Template.from_stack(stack)


def _of(tpl, rtype):
    return tpl.find_resources(rtype)


def test_bucket_privado_y_cifrado(tpl):
    tpl.has_resource_properties("AWS::S3::Bucket", {
        "PublicAccessBlockConfiguration": {
            "BlockPublicAcls": True, "BlockPublicPolicy": True,
            "IgnorePublicAcls": True, "RestrictPublicBuckets": True},
        "BucketEncryption": {"ServerSideEncryptionConfiguration": [
            {"ServerSideEncryptionByDefault": {"SSEAlgorithm": "AES256"}}]},
    })
    assert "WebsiteConfiguration" not in json.dumps(_of(tpl, "AWS::S3::Bucket"))


def test_bucket_policy_solo_cloudfront_de_esta_distribucion(tpl):
    (policy,) = _of(tpl, "AWS::S3::BucketPolicy").values()
    stmts = policy["Properties"]["PolicyDocument"]["Statement"]
    allows = [s for s in stmts if s["Effect"] == "Allow"]
    assert len(allows) == 1
    (a,) = allows
    assert a["Principal"] == {"Service": "cloudfront.amazonaws.com"}
    assert a["Action"] == "s3:GetObject"
    cond = a["Condition"]["StringEquals"]
    assert "AWS:SourceArn" in cond and "AWS:SourceAccount" in cond
    assert "distribution/" in json.dumps(cond["AWS:SourceArn"])
    # y se niega todo lo que no sea TLS
    assert any(s["Effect"] == "Deny" and s["Condition"] == {"Bool": {"aws:SecureTransport": "false"}} for s in stmts)


def test_cloudfront_https_oac_index_y_cabeceras(tpl):
    tpl.has_resource_properties("AWS::CloudFront::OriginAccessControl", {
        "OriginAccessControlConfig": {"OriginAccessControlOriginType": "s3",
                                      "SigningBehavior": "always", "SigningProtocol": "sigv4"}})
    tpl.has_resource_properties("AWS::CloudFront::Distribution", {"DistributionConfig": {
        "DefaultRootObject": "index.html",
        "DefaultCacheBehavior": {"ViewerProtocolPolicy": "redirect-to-https",
                                 "AllowedMethods": ["GET", "HEAD"],
                                 "ResponseHeadersPolicyId": Match.any_value()},
        "Origins": [Match.object_like({"OriginAccessControlId": Match.any_value(),
                                       "S3OriginConfig": {"OriginAccessIdentity": ""}})],
    }})
    (rhp,) = _of(tpl, "AWS::CloudFront::ResponseHeadersPolicy").values()
    sec = rhp["Properties"]["ResponseHeadersPolicyConfig"]["SecurityHeadersConfig"]
    assert sec["StrictTransportSecurity"]["AccessControlMaxAgeSec"] >= 31536000
    assert sec["FrameOptions"]["FrameOption"] == "DENY"
    assert sec["ContentTypeOptions"]["Override"] is True
    csp = json.dumps(sec["ContentSecurityPolicy"]["ContentSecurityPolicy"])
    for d in ("default-src 'self'", "script-src 'self'", "frame-ancestors 'none'", "object-src 'none'"):
        assert d in csp
    assert "unsafe-eval" not in csp and "script-src 'self' 'unsafe-inline'" not in csp


def test_cache_respeta_cache_control_del_origen(tpl):
    (cp,) = _of(tpl, "AWS::CloudFront::CachePolicy").values()
    cfg = cp["Properties"]["CachePolicyConfig"]
    assert cfg["MinTTL"] == 0  # un mínimo > 0 ignoraría el no-cache de index.html y config.js
    qs = cfg["ParametersInCacheKeyAndForwardedToOrigin"]["QueryStringsConfig"]
    assert qs == {"QueryStringBehavior": "whitelist", "QueryStrings": ["v"]}


def test_cors_solo_para_cloudfront(tpl):
    text = json.dumps(tpl.to_json())
    assert "127.0.0.1" not in text and "localhost" not in text
    assert "'*'" not in text
    # Cada valor de Access-Control-Allow-Origin apunta al dominio de la distribución
    for m in _of(tpl, "AWS::ApiGateway::Method").values():
        if m["Properties"]["HttpMethod"] == "OPTIONS":
            for ir in m["Properties"]["Integration"]["IntegrationResponses"]:
                origin = ir["ResponseParameters"]["method.response.header.Access-Control-Allow-Origin"]
                assert "WebDist" in json.dumps(origin) and "DomainName" in json.dumps(origin)
    for g in _of(tpl, "AWS::ApiGateway::GatewayResponse").values():
        assert "DomainName" in json.dumps(g["Properties"]["ResponseParameters"])
    for f in _of(tpl, "AWS::Lambda::Function").values():
        env = f["Properties"].get("Environment", {}).get("Variables", {})
        if "ALLOWED_ORIGIN" in env:
            assert "DomainName" in json.dumps(env["ALLOWED_ORIGIN"])


def test_cuota_de_la_key_de_demo(tpl):
    tpl.has_resource_properties("AWS::ApiGateway::UsagePlan", {
        "UsagePlanName": "webhookmedic-demo-plan",
        "Quota": {"Limit": 5000, "Period": "DAY"},
        "Throttle": {"RateLimit": 2, "BurstLimit": 5},
    })


def test_sin_politicas_administradas_ni_lambdas_extra(tpl):
    for r in _of(tpl, "AWS::IAM::Role").values():
        assert not r["Properties"].get("ManagedPolicyArns")
    assert len(_of(tpl, "AWS::Lambda::Function")) == 5  # api, worker, erp, store, lab: nada de auto-borrado
