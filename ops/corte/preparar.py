"""Crea un contexto cerrado desde dos archivos revisados y una lista externa."""
import argparse
import hashlib
import json
import re
import uuid
from pathlib import Path

HERE = Path(__file__).resolve().parent
PAYLOAD = ("corte.py", "Dockerfile")


def build(destination, plan):
    if destination.exists() or destination.is_symlink():
        raise FileExistsError("contexto ya utilizado")
    if set(plan) != {"stage", "ids", "refs", "media", "revision"}:
        raise ValueError("contrato")
    if (not re.fullmatch(r"[0-9a-f]{40}", plan["revision"])
            or plan["stage"] not in {"corte", "avance", "retorno"}
            or plan["media"] != "/app/media"
            or not plan["refs"]):
        raise ValueError("revisión, fase, directorio o testigo")
    if set(plan["ids"]) != {f"RAILWAY_{i}_ID" for i in ("PROJECT", "ENVIRONMENT", "SERVICE", "VOLUME")}:
        raise ValueError("identidades")
    for i in plan["ids"].values():
        if str(uuid.UUID(i)) != i:
            raise ValueError("ID")
    seen = set()
    for name, size, sha in plan["refs"]:
        if (not re.fullmatch(r"[^\\\x00-\x1f:]+", name)
                or any(part in ("", ".", "..") for part in name.split("/"))
                or name in seen or type(size) is not int or size < 1
                or not re.fullmatch("[a-f0-9]{64}", sha)):
            raise ValueError("referencia de medios")
        seen.add(name)
    stable = dict(plan, refs=sorted(plan["refs"]))
    attrs = (json.dumps(stable, ensure_ascii=True, sort_keys=True, separators=(",", ":"))
             + "\n").encode()
    output = {n: (HERE / n).read_bytes() for n in PAYLOAD}
    output["corte.json"] = attrs
    digest = hashlib.sha256()
    destination.mkdir(mode=0o700, parents=False)
    for n, data in sorted(output.items()):
        if (HERE / n).is_symlink():
            raise ValueError("enlace")
        with (destination / n).open("xb") as f:
            f.write(data)
        digest.update(n.encode() + b"\0" + hashlib.sha256(data).digest())
    return hashlib.sha256(attrs).hexdigest()[:20], digest.hexdigest()


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("plan", type=Path)
    p.add_argument("destino", type=Path)
    args = p.parse_args()
    print(*build(args.destino, json.loads(args.plan.read_bytes())))
