# Probar Bitakora en un Mac (rama `mac`)

Esta versión para Mac está escrita y simulada en Windows, pero no se ha compilado ni ejecutado en un Mac. Sigue los
pasos en orden: cada uno aísla una pieza, así un fallo dice exactamente qué arreglar. Guarda la salida de cada
error y `backend.log`.

## 0. Requisitos

- macOS 13 o posterior (mejor 14+: detecta qué app usa el micrófono). Apple Silicon recomendado.
- Herramientas de línea de comandos de Xcode: `xcode-select --install`
- Node 20+ (`brew install node@20` o nodejs.org) y git.

```sh
git clone -b mac https://github.com/BihotzStudio/bitakora.git
cd bitakora
```

## 1. Captura del audio del sistema (el ayudante Swift)

```sh
sh app/native/mac/build.sh
```

Si falla, el error de `swiftc` es lo primero que hay que arreglar. Luego pruébalo solo, con música sonando
(YouTube, Spotify):

```sh
app/native/mac/build/bitakora-audiotap | python3 -c "
import sys, struct, array, math
d = sys.stdin.buffer
rate = struct.unpack('<I', d.read(4))[0]; print('frecuencia', rate)
for _ in range(10):
    a = array.array('f', d.read(rate // 10 * 4))
    print('nivel %.3f' % math.sqrt(sum(x * x for x in a) / len(a)))
"
```

- La primera vez macOS pide «Grabación de pantalla y audio del sistema» para **Terminal** (desde Terminal, el permiso
  es de Terminal). Concédelo, cierra Terminal del todo y repite.
- Bien: `frecuencia 48000` y niveles por encima de 0.01 con música, cerca de 0 sin ella.
- Sin permiso: sale el mensaje «Sin permiso de Grabación de pantalla…» y el código 2.

## 2. Detección de llamadas (sin la app)

Necesita el Python de Bitakora: haz antes el paso 3 hasta que termine la instalación, o usa cualquier Python 3.12
con `pip install pyobjc-framework-Quartz`. Con una llamada de Google Meet abierta en Chrome y el micro activo:

```sh
PY="$HOME/Library/Application Support/Bitakora/runtime/python/bin/python"
"$PY" -c "
import sys; sys.path.insert(0, 'backend')
import macos, detector
print('micro:', macos.apps_using_mic())
print('ventanas:', [t for t in macos.window_titles() if t][:15])
print('detectado:', detector.classify())
"
```

- Bien: `micro` lista algo como `com.google.Chrome.helper /Applications/Google Chrome.app/…` y `detectado` da
  `('Google Meet', '<nombre de la reunión>')`. Repite con Teams y con Zoom.
- `micro: []` en macOS 14+ con la llamada abierta: falla la consulta a Core Audio (`macos.py`).
- `ventanas` vacío: falta el permiso de Grabación de pantalla.

## 3. La app desde el código

```sh
cd app
npm install
npm start
```

1. Sale el asistente de instalación: comprueba que el texto dice «Mac con N GB de memoria» y que los modelos son los
   recomendados. Pulsa **Instalar y empezar**: descarga uv, Python, Ollama (en `~/Applications`) y los modelos.
   Si falla: `~/Library/Application Support/Bitakora/setup.log`.
2. Al abrirse: pide el micrófono y explica una vez el permiso de pantalla.
3. Ventana: los semáforos no tapan el logo; Cmd+C / Cmd+V en una nota; Cmd+[ vuelve atrás; Cmd+Q pregunta si
   hay una grabación; cerrar la ventana la oculta y el icono de la barra de menús la vuelve a abrir.
4. **Ajustes → Audio:** aparecen tus micrófonos y «Todo el audio del Mac».
5. Únete a una llamada de prueba (Meet con otra persona, o un vídeo de YouTube sonando con el micro abierto):
   - aparece el aviso de reunión detectada y el botón flotante, también con la llamada a pantalla completa;
   - al transcribir salen tus frases y las de «los demás»;
   - al colgar, la grabación se para sola (como mucho ~45 s después de que la llamada suelte el micro);
   - las notas se generan con Ollama.
6. Reinicia el Mac sin abrir la app: Ollama debe arrancar cuando abras Bitakora (las notas funcionan).

El log del motor está en `~/Library/Application Support/Bitakora/backend.log` (las líneas `audiotap:` son del ayudante).

## 4. El instalador (.dmg)

```sh
cd app
npm run dist:mac
open release
```

Instala `Bitakora-<versión>-arm64.dmg` (o `-x64` en Intel) arrastrándolo a Aplicaciones y repite lo esencial del
paso 3. Ahora los permisos los pide **Bitakora**, no Terminal. Comprueba también la opción «Abrir Bitakora al
iniciar sesión»: tras reiniciar, debe arrancar oculta en la barra de menús.

## Empezar de cero

```sh
rm -rf "$HOME/Library/Application Support/Bitakora"
tccutil reset Microphone com.bitakora.app
tccutil reset ScreenCapture com.bitakora.app
```

## Cuando todo funcione

Si hace falta corregir algo, haz commit en esta rama `mac` y súbela. Cuando todo funcione, merge de la rama `mac`
en `main` (pull request en GitHub, o `git checkout main && git merge mac && git push`).
