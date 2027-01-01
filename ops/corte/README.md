# Imagen de corte: uso del operador

Esta carpeta es un cambio operativo local para revisión. No es el árbol de negocio, un middleware de Django, una administración alternativa ni una instrucción de despliegue productivo. No proporciona una vía por la que se pueda reactivar la web. El adaptador de pruebas de rutas anterior permitía iniciar WSGI; esta imagen no lo contiene. El lector de inventario, el custodio, el migrador y los clientes de aceptación no deben correr como hijos del respondedor.

## Compilar un contexto desechable y verificable

Preparar **fuera de Git** un JSON privado UTF-8. Datos de ejemplo ilustrativos e inválidos deliberadamente, nunca usar los UUID del laboratorio para otro destino:

~~~json
{
  "revision":"<40 dígitos hex de la revisión A o de integración revisada>",
  "stage":"corte",
  "media":"/app/media",
  "ids":{
    "RAILWAY_PROJECT_ID":"<uuid del proyecto>",
    "RAILWAY_ENVIRONMENT_ID":"<uuid del ambiente>",
    "RAILWAY_SERVICE_ID":"<uuid del servicio de las cuatro entradas>",
    "RAILWAY_VOLUME_ID":"<uuid físico del volumen que debe estar montado>"
  },
  "refs":[["<ruta relativa dentro de media>",123,"<sha256 de un testigo regular existente, no de la ruta>"]]
}
~~~

Los tres valores de stage son corte, avance y retorno; ninguno equivale a apertura. El SHA identifica **la asociación de fase**, no dice que la imagen contenga la aplicación. Las rutas del manifiesto pueden ser privadas: usar directorio con permisos exclusivos y testigo sin información personal estable y verificable, no referencias cambiantes ni el inventario completo de los archivos del negocio heredado. La prueba no crea archivos en el volumen. Ningún nombre o referencia se devuelve por red. La clave planificada para el volumen nuevo se obtiene de la copia aceptada, no se adivina ni se reutiliza el ID anterior. No aceptar una carpeta sin archivos testigo. Poner PORT explícitamente al puerto real de las rutas, entre 1024 y 65535. **No** definir a mano las variables de identidad de Railway ni las del montaje. Exigir MEDIA_ROOT=/app/media si está indicada y comprobar la raíz resuelta en la revisión de negocio real. Una ruta de lectura distinta en esa revisión es motivo de parada aunque el testigo pase.

En el directorio de esta revisión, con Python 3.13:

~~~text
python -B -m unittest -v test_corte
python -ISB preparar.py <plan-privado.json> <directorio-nuevo-fuera-de-git>
~~~

El destino no debe existir; el padre debe ser privado. Rechazar contextos heredados o con otros nombres: solo Dockerfile, corte.json y corte.py. No subir este directorio de trabajo completo. El preparador devuelve 20 hex de SHA-256 del contrato y la huella completa del conjunto ordenado de los tres archivos (nombre, NUL, SHA-256 binario por archivo). Repetir la construcción en otro directorio y comparar; contrastar además el fichero de Python contra la revisión, no confiar solo en la cabecera HTTP. Imagen de base fijada por digest, sin descargas de código de negocio, paquetes de Django, shell de arranque, migración ni vía basada en un flag. ID del proceso operativo SHA-256: e0224f81691b80d8239f99ffe69a55ab9eb69138722fd2e1b9fa31c75e4d1888. Digest del índice del proveedor: e7eb637a371cde6969075753238611dfda78dc9eeea4b5790708ebf4f1addee7.

## Contrato del servicio, no ejecutado en el destino real

1. Bloquear cambios de otros operadores, inicios, promoción automática de Git, cron, repositorios, integradores y revisiones históricas de negocio. Conservar instantánea de referencias y opciones. Preparar la revisión efectiva de mantenimiento, no vincular el código al PR por inferencia. Una revisión normal o su configuración de arranque no es un modo alternativo de esta imagen. Si se usa el empacado de Railway, construir con este Dockerfile y raíz de contexto de tres ficheros. No aplicarlo al repositorio completo.
2. Mantener en el servicio los dominios y el puerto; en las fases selladas: origen de imagen controlada, sin Start Command que reemplace el ENTRYPOINT, sin preDeployCommand, sin cron, un único proceso del respondedor, sin reinicio de aplicación por tarea o scheduler, ni healthcheck heredado de la aplicación. Sin secretos de aplicación, migración o escritura en el entorno de la revisión. Un contenedor aparte de predeploy puede ejecutarse sin volumen incluso con la barrera en el runtime. No usar el estado de una sonda como orden de migrar. Si hay una configuración de Git o predeploy histórica capaz de sustituir el contenedor, cortar su disparador y verificar que el despliegue que recibirá el siguiente reinicio es el sellado.
3. Cerrar la admisión de los productores, esperar drenaje verificado y la retirada terminal de todas las revisiones de negocio. No usar el comienzo de la compilación o el primer 503 como marca de corte. Conservar las barreras independientes SQL, de objeto y volumen, más gobierno de cambios. La plataforma puede exponer variables del servicio al lanzador o a una consola: vaciar el entorno de la aplicación sellada en su arranque **no** revoca esos accesos. Si una revisión conserva una capacidad de escritura o puede iniciarse una imagen histórica de negocio fuera del control, parar.
4. La única sonda de montaje es GET o HEAD exacto a /_corte/estado. 200 con X-Corte previsto y X-Admision cerrada confirma la sonda, no habilita negocio; los demás métodos y recursos reciben 503 sin cuerpo, sin cookie y sin caché. La sonda nunca es autenticación empresarial. Si el ID del servicio, proyecto, volumen, entorno, destino, montaje o referencias no coinciden, no admitir. Una pérdida detectada de aptitud durante la vida del proceso requiere arranque nuevo aunque el disco vuelva. Un fallo de construcción o recepción, otra revisión, un 502 o una desconexión no son una prueba positiva del bloqueo. Comprobar exterior con dominio propio y dos nativos y desde el DNS privado; repetir por réplica y ante reconexiones. No usar un redirect para aprobar. Validar el ID de despliegue efectivo, comando, revisión y montaje desde la plataforma y todas las zonas antes de seguir.
5. El servicio sintético ejecutó tres configuraciones selladas: A ba63577a42f92c1701f10e6a21611385e5269d37, B b9695189aa9f8b455f3fadac6e8e62ce60e99101, A. Una orden histórica de despliegue se admite **solo** para una imagen sellada ya auditada, con variables de ensayo, configuración actual y huella de contrato cotejadas. El botón de rollback hacia cualquier revisión anterior con la aplicación ya abierta **no** está dentro del control. No confiar en que la recuperación de variables conserve una contraseña nueva o un bloqueo. Si hacen falta imágenes, variables o referencias para admitir negocio se hará **una revisión diferente** con aprobación de dos responsables, tras el corte conjunto y su recuperación privada. Mantener la barrera base antes y durante un lector o migrador; no montar un volumen por duplicado. Al terminar, retirar credenciales temporales y comprobar íntegramente el acceso del negocio solo bajo control. Un rol de consulta no constituye una pausa empresarial.

No usar el contexto sintético, sus credenciales ni sus destinos en el origen. Identificadores de revisión, resultados, requisitos de admisión e inventario: en la matriz operativa existente, no en la imagen.
