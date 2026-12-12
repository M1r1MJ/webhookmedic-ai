"""Publica la página web/ en el bucket privado y la sirve por CloudFront.

    $env:AWS_PROFILE = "mi-perfil"
    .venv\\Scripts\\python scripts\\publish_web.py             # publica e invalida
    .venv\\Scripts\\python scripts\\publish_web.py --dry-run   # solo muestra qué subiría

Pasos:
  1. Lee las salidas del stack (bucket, distribución, API).
  2. Genera web/config.js con la key de demo (nunca la imprime; el archivo está en .gitignore).
  3. Versiona CSS y JS con el hash de su contenido (?v=...) en el index.html que se sube,
     para poder darles caché larga sin que el navegador se quede con una versión vieja.
  4. Sube web/ con su Content-Type y Cache-Control:
       index.html, config.js           -> no-cache (siempre se revalidan)
       CSS, JS (versionados), fuentes  -> public, max-age=31536000, immutable
       licencias de fuentes            -> public, max-age=86400
  5. Borra del bucket lo que ya no existe en web/ y crea una invalidación /* en CloudFront.

No sube config.example.js ni archivos ocultos. El repo nunca recibe config.js.
"""
import argparse
import hashlib
import re
import sys
import time
from pathlib import Path

import boto3

sys.path.insert(0, str(Path(__file__).resolve().parent))
from write_web_config import REGION, ConfigError, stack_outputs, write_config  # noqa: E402

WEB = Path(__file__).resolve().parent.parent / "web"
SKIP = {"config.example.js"}

NO_CACHE = "no-cache, max-age=0, must-revalidate"
LONG = "public, max-age=31536000, immutable"
DAY = "public, max-age=86400"

TYPES = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".woff2": "font/woff2",
    ".txt": "text/plain; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".ico": "image/x-icon",
}


def cache_control(key: str) -> str:
    if key in ("index.html", "config.js"):
        return NO_CACHE
    if key.endswith((".css", ".js", ".woff2")):
        return LONG
    return DAY


def collect() -> dict[str, bytes]:
    files = {}
    for p in sorted(WEB.rglob("*")):
        rel = p.relative_to(WEB).as_posix()
        if p.is_dir() or rel in SKIP or any(part.startswith(".") for part in p.relative_to(WEB).parts):
            continue
        if p.suffix not in TYPES:
            raise SystemExit(f"Tipo de archivo sin Content-Type conocido: {rel}")
        files[rel] = p.read_bytes()
    if "index.html" not in files or "config.js" not in files:
        raise SystemExit("Faltan web/index.html o web/config.js")
    return files


def version_assets(files: dict[str, bytes]) -> dict[str, bytes]:
    """En el index.html que se sube, agrega ?v=<hash> a cada CSS/JS de assets/ que referencia."""
    html = files["index.html"].decode("utf-8")

    def stamp(m):
        path = m.group(2)
        if path not in files:
            raise SystemExit(f"index.html referencia {path}, que no existe en web/")
        h = hashlib.sha256(files[path]).hexdigest()[:10]
        return f'{m.group(1)}="{path}?v={h}"'

    html, n = re.subn(r'(src|href)="(assets/[^"?#]+\.(?:css|js))"', stamp, html)
    if n == 0:
        raise SystemExit("No encontré CSS/JS que versionar en index.html")
    files = dict(files)
    files["index.html"] = html.encode("utf-8")
    return files


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")  # acentos legibles en la consola de Windows
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--dry-run", action="store_true", help="no sube ni invalida; solo muestra el plan")
    ap.add_argument("--no-wait", action="store_true", help="no esperar a que termine la invalidación")
    args = ap.parse_args()

    out = stack_outputs()
    bucket, dist_id, url = out.get("WebBucketName"), out.get("WebDistributionId"), out.get("WebUrl")
    if not (bucket and dist_id and url):
        print("El stack no tiene WebBucketName/WebDistributionId/WebUrl: ¿ya se desplegó el paso 3?", file=sys.stderr)
        return 1

    if not args.dry_run:
        try:
            write_config(out)
        except ConfigError as e:
            print(e, file=sys.stderr)
            return 1
        print("config.js generado (key de demo escrita, no se muestra).")
    elif not (WEB / "config.js").exists():
        print("(dry-run) web/config.js aún no existe; se generaría al publicar.")
        (WEB / "config.js").write_text("/* dry-run */\n", encoding="utf-8")

    files = version_assets(collect())

    print(f"\nBucket s3://{bucket}  ->  {url}")
    for key, body in files.items():
        print(f"  {key:<52} {len(body):>8} B  {cache_control(key)}")

    s3 = boto3.client("s3", region_name=REGION)
    existing = set()
    for page in s3.get_paginator("list_objects_v2").paginate(Bucket=bucket):
        existing.update(o["Key"] for o in page.get("Contents", []))
    stale = sorted(existing - set(files))
    for k in stale:
        print(f"  (se borra) {k}")

    if args.dry_run:
        print("\n--dry-run: no se subió ni se invalidó nada.")
        return 0

    for key, body in files.items():
        s3.put_object(Bucket=bucket, Key=key, Body=body,
                      ContentType=TYPES[Path(key).suffix], CacheControl=cache_control(key))
    if stale:
        s3.delete_objects(Bucket=bucket, Delete={"Objects": [{"Key": k} for k in stale], "Quiet": True})
    print(f"\nSubidos {len(files)} archivos; borrados {len(stale)}.")

    cf = boto3.client("cloudfront", region_name="us-east-1")  # CloudFront es global; su API vive en us-east-1
    inv = cf.create_invalidation(DistributionId=dist_id, InvalidationBatch={
        "Paths": {"Quantity": 1, "Items": ["/*"]},
        "CallerReference": f"publish-{int(time.time())}",
    })["Invalidation"]
    print(f"Invalidación {inv['Id']} creada (/*).")
    if not args.no_wait:
        cf.get_waiter("invalidation_completed").wait(
            DistributionId=dist_id, Id=inv["Id"], WaiterConfig={"Delay": 10, "MaxAttempts": 60})
        print("Invalidación completada.")
    print(f"\nPágina publicada: {url}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
