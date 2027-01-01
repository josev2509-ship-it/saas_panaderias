"""Imagen de cuarentena. Nunca importa Django ni decide abrir la aplicación."""
import hashlib
import json
import os
import re
import socket
import stat
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent
MEDIA = Path("/app/media")
META = ROOT / "corte.json"


def sha(b):
    return hashlib.sha256(b).hexdigest()


def inspect_mount(plan, env, *, root=MEDIA, mountinfo="/proc/self/mountinfo"):
    # Tanto el contrato como la asociación física deben coincidir.
    if env.get("RAILWAY_VOLUME_MOUNT_PATH") != str(root) or str(root) != plan["media"]:
        return False
    if env.get("MEDIA_ROOT", str(root)) != str(root):
        return False
    if not all(env.get(k) == expected and expected for k, expected in plan["ids"].items()):
        return False
    if root.resolve(strict=True) != root or not root.is_mount():
        return False
    mounts = [line.split()[4] for line in Path(mountinfo).read_text().splitlines()]
    if mounts.count(str(root)) != 1 or any(p.startswith(str(root) + "/") for p in mounts):
        return False
    if not plan["refs"]:
        return False
    for item, size, digest in plan["refs"]:
        parts = item.split("/")
        if any(p in ("", ".", "..") or "\\" in p for p in parts):
            return False
        path = root / item
        if not stat.S_ISREG(path.lstat().st_mode) or path.resolve(strict=True) != path:
            return False
        with open(path, "rb", opener=lambda p, flags: os.open(
                p, flags | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_NOATIME)) as src:
            before = os.fstat(src.fileno())
            if not stat.S_ISREG(before.st_mode) or size != before.st_size:
                return False
            if hashlib.file_digest(src, "sha256").hexdigest() != digest:
                return False
            after = os.fstat(src.fileno())
        if before != after or path.stat() != after:
            return False
    return True


def make_guard(blob, env, check=inspect_mount):
    plan = json.loads(blob)
    if (set(plan) != {"revision", "ids", "media", "refs", "stage"}
            or plan["stage"] not in ("corte", "avance", "retorno")
            or not re.fullmatch("[0-9a-f]{40}", plan["revision"])
            or set(plan["ids"]) != {"RAILWAY_PROJECT_ID", "RAILWAY_ENVIRONMENT_ID",
                                    "RAILWAY_SERVICE_ID", "RAILWAY_VOLUME_ID"}):
        raise ValueError("contrato")
    challenge = sha(blob)[:20]

    def ok():
        try:
            return check(plan, env)
        except (OSError, ValueError, TypeError, KeyError, IndexError):
            return False

    # Nunca recuperar aptitud en caliente tras un arranque inválido.
    admitted = ok()

    class Closed(BaseHTTPRequestHandler):
        server_version = "Corte"
        sys_version = ""
        timeout = 5
        protocol_version = "HTTP/1.0"

        def log_message(self, *args):
            pass

        def handle_expect_100(self):
            return False

        def __getattr__(self, name):
            if name.startswith("do_"):
                return self.closed
            raise AttributeError(name)

        def closed(self):
            nonlocal admitted
            self.close_connection = True
            probe = self.path == "/_corte/estado" and self.command in ("GET", "HEAD")
            if probe and not ok():
                admitted = False
            self.send_response_only(200 if probe and admitted else 503)
            self.send_header("X-Corte", challenge)
            self.send_header("X-Admision", "cerrada")
            self.send_header("Connection", "close")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Retry-After", "300")
            self.send_header("Content-Length", "0")
            self.end_headers()
    return Closed


class Listen(ThreadingHTTPServer):
    address_family = socket.AF_INET6
    daemon_threads = True
    def server_bind(self):
        self.socket.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
        super().server_bind()

    def handle_error(self, *args):
        pass


def main():
    if len(sys.argv) != 1 or not sys.flags.isolated or not sys.flags.no_site:
        raise SystemExit(78)
    blob = META.read_bytes()
    # Sin configuración de Django, S3, correo, workers o SQL en el proceso.
    names = ("PORT", "RAILWAY_PROJECT_ID", "RAILWAY_ENVIRONMENT_ID", "RAILWAY_SERVICE_ID",
             "RAILWAY_VOLUME_ID", "RAILWAY_VOLUME_MOUNT_PATH", "MEDIA_ROOT")
    cfg = {k: os.environ[k] for k in names if k in os.environ}
    os.environ.clear()
    port = int(cfg["PORT"])
    if not 1024 <= port <= 65535:
        raise SystemExit(78)
    if os.geteuid() == 0:
        # Únicamente lectura sin atime de un volumen de datos no propiedad del lector.
        import ctypes
        import resource
        libc = ctypes.CDLL(None, use_errno=True)
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
        if libc.prctl(38, 1, 0, 0, 0) != 0:
            raise SystemExit(78)
        class H(ctypes.Structure):
            _fields_ = [("version", ctypes.c_uint32), ("pid", ctypes.c_int)]
        class Cap(ctypes.Structure):
            _fields_ = [(f, ctypes.c_uint32) for f in ("effective", "permitted", "inheritable")]
        bit = 1 << 3  # CAP_FOWNER (O_NOATIME). No SYS_ADMIN, sin remount.
        a = (Cap * 2)(Cap(bit, bit, 0), Cap(0, 0, 0))
        if libc.capset(ctypes.byref(H(0x20080522, 0)), a) != 0:
            raise SystemExit(78)
    os.chdir("/")
    handler = make_guard(blob, cfg)
    print("CORTE revision=" + sha(blob)[:20] + " estado=cerrado", flush=True)
    with Listen(("::", port), handler) as server:
        server.serve_forever()


if __name__ == "__main__":
    main()
