"""Solo sintético. Ejecutar en este directorio: python -B -m unittest -v test_corte.py."""
import hashlib
from contextlib import closing
import http.client
import json
import os
import sys
import tempfile
import threading
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

import corte
import preparar


class CorteTest(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.root = Path(d.name).resolve()
        self.file = self.root / "medio"
        self.file.write_bytes(b"prueba")
        self.ids = {f"RAILWAY_{n}_ID": str(uuid.uuid4()) for n in (
            "PROJECT", "ENVIRONMENT", "SERVICE", "VOLUME")}
        self.plan = dict(ids=self.ids.copy(), stage="corte", revision="9"*40,
                         media="/app/media", refs=[["medio", 6, corte.sha(b"prueba")]])
        self.cfg = dict(self.ids, RAILWAY_VOLUME_MOUNT_PATH=str(self.root))
        self.mount = self.root / "mountinfo"
        self.mount.write_text(f"12 19 99:99 / {self.root} rw - prueba\n")
        self.conf = self.root / "ensayo"

    def local(self):
        plan = dict(self.plan, media=str(self.root))
        with (patch.object(Path, "is_mount", return_value=True),
              patch.object(os, "O_NOATIME", getattr(os, "O_NOATIME", 0), create=True),
              patch.object(os, "O_NONBLOCK", getattr(os, "O_NONBLOCK", 0), create=True),
              patch.object(os, "O_NOFOLLOW", getattr(os, "O_NOFOLLOW", 0), create=True)):
            return corte.inspect_mount(plan, self.cfg, root=self.root, mountinfo=self.mount)

    def test_01_montaje_valido_sin_modificar(self):
        self.assertTrue(self.local())
        self.assertEqual(self.file.read_bytes(), b"prueba")

    def test_02_ruta_de_runtime(self):
        self.cfg["MEDIA_ROOT"] = "/tmp/media"
        self.assertFalse(self.local())

    def test_03_ausente_y_oculto(self):
        self.mount.write_text("8 19 99:30 / / rw\n")
        self.assertFalse(self.local())
        self.mount.write_text(f"12 19 99:99 / {self.root} rw\n13 19 92:9 / {self.root}/otro rw\n")
        self.assertFalse(self.local())

    def test_04_otra_identidad(self):
        for k in self.ids:
            with self.subTest(variable=k), patch.dict(self.cfg, {k:str(uuid.uuid4())}):
                self.assertFalse(self.local())

    def test_05_archivo_en_otra_ruta_o_corrupto(self):
        self.plan["refs"][0][2] = "0"*64
        self.assertFalse(self.local())
        self.plan["refs"][0][0] = "../medio"
        self.assertFalse(self.local())
        self.plan["refs"][0][0] = "falta"
        with self.assertRaises(FileNotFoundError):
            self.local()

    def test_06_fases_no_aceptan_habilitacion(self):
        for k in ("abierto", "deploy", "", "reanudar"):
            with self.subTest(k=k), self.assertRaises(ValueError):
                preparar.build(self.conf, dict(self.plan, stage=k))

    def test_07_no_reutilizar_contexto_o_colar_secretos(self):
        with self.assertRaises(ValueError):
            preparar.build(self.conf, dict(self.plan, DATABASE_URL="falso"))
        with patch.dict(os.environ, {"PYTHONPATH": "...", "AWS_SECRET_ACCESS_KEY": "solo-prueba"}):
            preparing = preparar.build(self.conf, self.plan)
        self.assertEqual(sorted(t.name for t in self.conf.iterdir()),
                         ["Dockerfile", "corte.json", "corte.py"])
        self.assertEqual(preparing, preparar.build(self.root/"otra", self.plan))
        self.assertNotIn(b"solo-prueba",(self.conf/"corte.json").read_bytes())
        with self.assertRaises(FileExistsError):
            preparar.build(self.conf, self.plan)

    def test_08_nombres_y_referencias(self):
        for bad in ("../../escape", "/etc/passwd", "x\\y", "./otra", "\\", "q//x"):
            with self.subTest(name=bad), self.assertRaises(ValueError):
                preparar.build(self.conf, dict(self.plan, refs=[[bad,1,"1"*64]]))

    def test_09_comando_historico_sin_entrada_al_negocio(self):
        img = (preparar.HERE/"Dockerfile").read_text().strip()
        self.assertRegex(img.splitlines()[0], r"^FROM python:[^ @]+@sha256:[0-9a-f]{64}$")
        self.assertEqual(img.splitlines()[1:], [
            "WORKDIR /opt/corte", "COPY corte.py corte.json /opt/corte/",
            'ENTRYPOINT ["/usr/local/bin/python","-ISB","/opt/corte/corte.py"]'])
        with patch.object(sys, "argv", ["corte.py","manage.py","migrate"]):
            with self.assertRaises(SystemExit) as ex:
                corte.main()
        self.assertEqual(ex.exception.code,78)
        import ast
        allowed={"pathlib","re","os","socket","http.server","ctypes","resource","stat","hashlib","json","sys"}
        tree = ast.parse((preparar.HERE/"corte.py").read_text(encoding="utf-8"))
        imports = {n.module for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)}
        imports.update(t.name for n in ast.walk(tree) if isinstance(n, ast.Import) for t in n.names)
        self.assertFalse(imports-allowed)
        self.assertFalse(any(isinstance(n, ast.Call)and isinstance(n.func,ast.Name)
                             and n.func.id in ("exec","eval","__import__") for n in ast.walk(tree)))

    def test_10_http_en_frio_reinicio_y_retorno(self):
        from http.server import ThreadingHTTPServer
        for stage in ("corte","avance","retorno"):
            for historical in ("abierto", "False", None):
                with self.subTest(stage=stage,old=historical):
                    flags={"MAINTENANCE":historical,"C39_MODE":"ensayo","PORT":"8080"}
                    body=json.dumps(dict(self.plan,stage=stage)).encode()
                    state=[True]
                    handler=corte.make_guard(body,flags,lambda p,e:state[0])
                    with ThreadingHTTPServer(("127.0.0.1",0),handler) as srv:
                        a=threading.Thread(target=srv.serve_forever,args=(0.03,),daemon=True)
                        a.start()
                        try:
                            for verb,path,status in [("GET","/_corte/estado",200),("POST","/_corte/estado",503),
                                                     ("GET","/media/reporte.pdf",503),("GET","/admin/",503),
                                                     ("GET","/",503),("PUT","/",503),("PATCH","/tarea/",503),
                                                     ("DELETE","/",503),("OPTIONS","/api/",503),("HEAD","/",503),
                                                     ("POST","/health",503),("TRACE","/",503)]:
                                with closing(http.client.HTTPConnection("127.0.0.1",srv.server_port,timeout=3)) as link:
                                    link.request(verb,path,headers={"Cookie":"sessionid=falso","Host":"demo.invalid"})
                                    response=link.getresponse()
                                    self.assertEqual(response.status,status)
                                    self.assertIsNone(response.headers.get("Set-Cookie"))
                                    self.assertEqual(response.read(),b"")
                                    self.assertEqual(response.getheader("X-Corte"),hashlib.sha256(body).hexdigest()[:20])
                        finally:
                            srv.shutdown()
                            a.join(3)
                        self.assertFalse(a.is_alive())

    def test_11_no_abrir_si_falta_o_se_pierde_el_montaje(self):
        from http.server import ThreadingHTTPServer
        for initial in (False,True):
            state=[initial]
            h=corte.make_guard(json.dumps(self.plan).encode(),{},lambda p,e:state[0])
            with ThreadingHTTPServer(("127.0.0.1",0),h)as srv:
                for step,good in enumerate((initial,False,True)):
                    state[0]=good
                    t=threading.Thread(target=srv.handle_request,daemon=True)
                    t.start()
                    with closing(http.client.HTTPConnection("127.0.0.1",srv.server_port,timeout=3)) as connection:
                        connection.request("GET","/_corte/estado")
                        with connection.getresponse()as response:
                            self.assertEqual(response.status,200 if initial and step==0 else 503)
                    t.join(3)
                    self.assertFalse(t.is_alive())


if __name__=="__main__":
    unittest.main()
