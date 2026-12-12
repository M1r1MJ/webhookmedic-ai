"""Escribe web/config.js con la URL de la API y la key de DEMO, leídas del stack desplegado.

    $env:AWS_PROFILE = "mi-perfil"
    .venv\\Scripts\\python scripts\\write_web_config.py

Normalmente no hace falta llamarlo solo: scripts/publish_web.py lo usa antes de subir la página.

- Nunca imprime la key.
- web/config.js está en .gitignore: la key no se sube al repo.
- Usa solo la key de demo (plan de 5,000 llamadas/día), nunca la de operador.
"""
import json
import sys
from pathlib import Path

import boto3

STACK = "WebhookMedicStack"
REGION = "us-east-2"
OUT = Path(__file__).resolve().parent.parent / "web" / "config.js"


class ConfigError(RuntimeError):
    pass


def stack_outputs(session=None) -> dict:
    cfn = (session or boto3).client("cloudformation", region_name=REGION)
    return {o["OutputKey"]: o["OutputValue"]
            for o in cfn.describe_stacks(StackName=STACK)["Stacks"][0].get("Outputs", [])}


def write_config(outputs: dict, session=None) -> dict:
    """Escribe web/config.js. Devuelve solo datos públicos (nunca la key)."""
    api_url, key_id = outputs.get("ApiUrl"), outputs.get("DemoApiKeyId")
    if not api_url or not key_id:
        raise ConfigError("El stack no tiene ApiUrl o DemoApiKeyId: ¿ya se desplegó la Fase 2?")

    key = (session or boto3).client("apigateway", region_name=REGION).get_api_key(apiKey=key_id, includeValue=True)
    if key.get("name") != "webhookmedic-demo-key":  # defensa: jamás escribir la key de operador
        raise ConfigError("La key encontrada no es la de demo; no se escribe nada.")

    cfg = {"apiUrl": api_url.rstrip("/"), "apiKey": key["value"]}
    OUT.write_text(
        "/* Generado por scripts/write_web_config.py. Ignorado por git: no lo subas al repo. */\n"
        f"window.WEBHOOKMEDIC_CONFIG = {json.dumps(cfg)};\n",
        encoding="utf-8",
    )
    return {"path": OUT, "apiUrl": cfg["apiUrl"]}


def main() -> int:
    try:
        info = write_config(stack_outputs())
    except ConfigError as e:
        print(e, file=sys.stderr)
        return 1
    print(f"Listo: web/config.js (API {info['apiUrl']}; key de demo escrita, no se muestra).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
