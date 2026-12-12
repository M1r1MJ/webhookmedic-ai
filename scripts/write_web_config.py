"""Escribe web/config.js con la URL de la API y la key de DEMO, leídas del stack desplegado.

    $env:AWS_PROFILE = "mi-perfil"
    .venv\\Scripts\\python scripts\\write_web_config.py

- Nunca imprime la key.
- web/config.js está en .gitignore: la key no se sube al repo.
- Usa solo la key de demo (plan de 20,000 llamadas/día), nunca la de operador.
"""
import json
import sys
from pathlib import Path

import boto3

STACK = "WebhookMedicStack"
REGION = "us-east-2"
OUT = Path(__file__).resolve().parent.parent / "web" / "config.js"


def main() -> int:
    cfn = boto3.client("cloudformation", region_name=REGION)
    outputs = {o["OutputKey"]: o["OutputValue"]
               for o in cfn.describe_stacks(StackName=STACK)["Stacks"][0].get("Outputs", [])}
    api_url, key_id = outputs.get("ApiUrl"), outputs.get("DemoApiKeyId")
    if not api_url or not key_id:
        print("El stack no tiene ApiUrl o DemoApiKeyId: ¿ya se desplegó la Fase 2?", file=sys.stderr)
        return 1

    key = boto3.client("apigateway", region_name=REGION).get_api_key(apiKey=key_id, includeValue=True)
    if key.get("name") != "webhookmedic-demo-key":  # defensa: jamás escribir la key de operador
        print("La key encontrada no es la de demo; no se escribe nada.", file=sys.stderr)
        return 1

    cfg = {"apiUrl": api_url.rstrip("/"), "apiKey": key["value"]}
    OUT.write_text(
        "/* Generado por scripts/write_web_config.py. Ignorado por git: no lo subas al repo. */\n"
        f"window.WEBHOOKMEDIC_CONFIG = {json.dumps(cfg)};\n",
        encoding="utf-8",
    )
    print(f"Listo: {OUT.relative_to(OUT.parent.parent)} (API {cfg['apiUrl']}; key de demo escrita, no se muestra).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
