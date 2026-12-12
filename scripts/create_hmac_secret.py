"""Crea (o rota con --rotate) el secreto HMAC en SSM Parameter Store como SecureString.

CloudFormation/CDK no puede crear parámetros SecureString, por eso va en un script aparte.
El valor nunca se imprime.

  $env:AWS_PROFILE = "mi-perfil"
  .venv\\Scripts\\python scripts\\create_hmac_secret.py           # crea si no existe
  .venv\\Scripts\\python scripts\\create_hmac_secret.py --rotate  # reemplaza el valor
"""
import secrets
import sys

import boto3

NAME = "/webhookmedic/hmac-secret"
REGION = "us-east-2"


def main() -> int:
    rotate = "--rotate" in sys.argv
    ssm = boto3.client("ssm", region_name=REGION)
    try:
        ssm.get_parameter(Name=NAME)
        exists = True
    except ssm.exceptions.ParameterNotFound:
        exists = False

    if exists and not rotate:
        print(f"{NAME} ya existe; no se modificó (usa --rotate para reemplazarlo).")
        return 0

    kwargs = {
        "Name": NAME,
        "Value": secrets.token_urlsafe(48),
        "Type": "SecureString",  # cifrado con la llave administrada aws/ssm (sin costo)
        "Description": "Secreto HMAC de WebhookMedic AI",
    }
    if exists:
        kwargs["Overwrite"] = True  # SSM no acepta Tags junto con Overwrite
    else:
        kwargs["Tags"] = [{"Key": "project", "Value": "webhookmedic-ai"}]
    ssm.put_parameter(**kwargs)
    print(f"{NAME} {'rotado' if exists else 'creado'} como SecureString en {REGION}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
