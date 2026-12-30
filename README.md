# Directo · Validación DID

Portal para cruzar uno o varios CSV con una base CCT versionada. FastAPI sirve la interfaz y la API desde el mismo origen. SQLite conserva versiones, usuarios y reportes. No requiere Node ni conexión a VICIdial.

## Prueba local en Linux con Python 3.12

Ejecuta como usuario sin privilegios desde el directorio del repositorio.

```bash
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
umask 077
read -rs -p 'Clave inicial de admin (mínimo 12 caracteres): ' CCT_PASSWORD
export CCT_PASSWORD
python -c 'import app' && unset CCT_PASSWORD
uvicorn app:app --host 127.0.0.1 --port 8098 --no-access-log
```

Abrir http://127.0.0.1:8098/ e ingresar con admin. La variable solo inicializa una base vacía. Los datos quedan en ~/.cct/portal.db. Para cambiar la ubicación, exportar CCT_DATA antes de inicializar y usar siempre la misma ruta. El directorio debe ser privado y estar fuera de la raíz web.

## Operación

1. En Base CCT, seleccionar un CSV con DID y ruta. Revisar la muestra de 10 filas y confirmar los campos. Si se cambia el separador, la codificación o el encabezado, volver a leer la muestra.
2. Reemplazar descarta las asociaciones ausentes en el archivo. Agregar conserva todas las existentes. Actualizar rutas sustituye únicamente las rutas de los DIDs incluidos. Revisar las cantidades antes de activar. Versiones permite reactivar una base anterior.
3. En Nueva validación, seleccionar hasta 100 CSV. Elegir Sin ruta si solo hay números. Se compara cada combinación única con todas las rutas del DID. Las rutas se comparan literalmente, quitando espacios en los extremos. Un DID puede generar varias filas y cuenta una vez en el resumen de coincidencias.
4. En Historial, seleccionar reportes para Excel o ZIP. Ver permite filtrar y descargar CSV. Las incidencias señalan la línea física final del registro. Los CSV protegen campos con prefijos de fórmula mediante apóstrofo. Importar DID como texto en Excel para conservar ceros iniciales.
5. Usuarios permite alta, cambio de contraseña y baja de analistas. Un analista solo consulta sus reportes. Puede conocer rutas mediante consultas y cruces, por lo que el acceso debe limitarse a personal autorizado.

Ejemplo ficticio para guardar como CSV localmente

```csv
ID,Número,Observación,Ruta
1,0012345678,"texto, adicional",MED
2,0012345678,otro,SAAX
```

## Despliegue interno

En un servidor con Python 3.12, preparar /opt/ValidacionDID y un usuario de servicio cct. Crear /var/lib/cct con propietario cct y permisos 0700. Inicializar como ese usuario con CCT_DATA=/var/lib/cct siguiendo los pasos anteriores. Ejemplo de unidad systemd para /etc/systemd/system/cct.service

```ini
[Unit]
Description=Directo Validacion DID
After=network.target

[Service]
User=cct
WorkingDirectory=/opt/ValidacionDID
Environment=CCT_DATA=/var/lib/cct
ExecStart=/opt/ValidacionDID/.venv/bin/uvicorn app:app --host 127.0.0.1 --port 8098 --no-access-log --forwarded-allow-ips 127.0.0.1
UMask=0077
NoNewPrivileges=true
PrivateTmp=true
Restart=on-failure

[Install]
WantedBy=multi-user.target
```

Tras verificar rutas y puerto ejecutar systemctl daemon-reload y systemctl enable --now cct. Ejemplo para un VirtualHost Apache HTTPS dedicado con proxy, proxy_http y headers habilitados

```apache
RequestHeader set X-Forwarded-Proto "https"
LimitRequestBody 263192576
ProxyPass / http://127.0.0.1:8098/ timeout=600
ProxyPassReverse / http://127.0.0.1:8098/
```

Antes de habilitar acceso, restringir a VPN o red interna, limitar intentos de inicio de sesión en el proxy y excluir parámetros de consulta de los logs (pueden contener DIDs). Comprobar configuración y TLS. No publicar el directorio de datos. Configurar respaldos SQLite consistentes y definir retención. Las versiones y reportes se conservan sin purga automática.

## Límites y pruebas

250 MiB por archivo. Cada CSV se envía en la previsualización y de nuevo al procesar. Solo se guardan las columnas seleccionadas, metadatos e incidencias. La carga es secuencial, sin cola persistente. SQLite serializa escrituras. Probar capacidad de disco, tiempos y concurrencia con el volumen esperado antes de producción. El historial y la auditoría muestran los 100 registros más recientes. Para actualizar dependencias, repetir las pruebas.

```bash
python -m pip install httpx==0.28.1
python test_portal.py
```

Las pruebas usan una base temporal aislada.
