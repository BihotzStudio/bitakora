# Bitakora: notas de reuniones en local, estilo Granola

App de escritorio para Windows que:

- **Detecta reuniones** de Teams y Google Meet (mira qué app está usando el micrófono) y te avisa un minuto antes de cada evento del calendario de Outlook.
- **Transcribe en local** tu micrófono («Yo») y el audio del sistema («Ellos») con Whisper large-v3-turbo en la GPU.
- **Escribe las notas** al terminar, partiendo de lo que tú anotaste, con `qwen3:14b` en Ollama. Lo que escribiste tú sale en negro y lo que añade la IA, en gris.
- **Las guarda en Obsidian**: crea la nota de la reunión, la transcripción y notas de *Personas* y *Temas* con su historial, que van formando una base de conocimiento enlazada.
- **Te avisa en directo** cuando surge una duda o se vuelve a debatir algo que ya quedó claro en otra reunión («↺ Ya se resolvió en una reunión») o en tu documentación («📄 Ya está documentado»). Si la reunión solo continúa un tema anterior (avances, seguir con lo acordado), no avisa. Funciona en dos pasos con `qwen3:8b`: primero detecta si en el último minuto hay una duda o un debate de verdad y lo formula como pregunta; después busca esa pregunta en el vault (`bge-m3`) y solo avisa si una nota anterior la responde de forma cerrada, con una cita literal que se comprueba en código. Lo que quedó «pendiente» o «sin definir» no cuenta.
- **Te sugiere algo cuando la reunión se atasca** en una duda o un debate que ninguna nota resuelve («💡 Sugerencia»): un criterio para decidir, la opción que encaja y por qué, un riesgo que nadie ha dicho o la pregunta exacta que habría que hacer. Para no molestar, solo sale si la duda importa (bloquea una decisión o un trabajo), si sigue sin resolverse en la siguiente comprobación (o el debate está claramente atascado), si el modelo tiene algo concreto que aportar (si no, calla), y como mucho una vez cada 8 minutos y 4 veces por reunión. Se desactiva en Ajustes → Obsidian y conocimiento → Avisos en directo.
- **Pensada para reuniones técnicas en español con términos en inglés.** Hay un glosario técnico que orienta a Whisper, y antes de escribir las notas se corrigen los términos mal transcritos (p. ej. «pul request» → «pull request»). El glosario se amplía solo con cada reunión y se edita en Ajustes.

Ningún audio ni texto sale del ordenador. Lo único que usa la red es la consulta al calendario.

## Estructura

```
backend/   Python (FastAPI en 127.0.0.1:8765)
  audio.py          captura micro + loopback WASAPI, segmentación por pausas
  transcriber.py    faster-whisper (CUDA, float16)
  recorder.py       sesión en directo + aviso de temas ya tratados y sugerencias en debates
  detector.py       detección de llamadas (registro de privacidad de Windows + títulos de ventana)
  teams_call.py     llamada de Teams, participantes, quién habla y aviso en el chat (UI Automation)
  briefs.py         resumen antes de una reunión a partir de las anteriores
  series.py         reuniones recurrentes: histórico en la app y página en Obsidian
  vault_maintenance.py  orden diario del vault (carpetas por fecha, duplicados, enlaces, nombres ignorados)
  graph.py          notas y enlaces del vault para el grafo
  calendar_source.py Microsoft Graph (MSAL) o URL ICS
  notes.py          prompts para notas mejoradas y metadatos
  obsidian.py       escritura en el vault
  knowledge.py      índice semántico del vault (+ otras carpetas)
app/       Electron + React (Vite, TipTap)
```

Los datos de la app (SQLite, ajustes, audio, modelos de voz y token) se guardan en `%APPDATA%\Bitakora` (`%APPDATA%\MeetingNotes` en instalaciones anteriores). Python y sus paquetes van en `%LOCALAPPDATA%\Bitakora`.

## Puesta en marcha

1. Descarga `Bitakora Setup x.y.z.exe` de la página de *Releases* y ábrelo. Se instala solo para tu usuario, sin permisos de administrador, y abre la app.
2. En la pantalla de bienvenida pulsa **Instalar y empezar**. Tu nombre, la carpeta de notas (`Documentos\Bitakora`) y el arranque con Windows vienen ya rellenados.

En la bienvenida aparecen ya elegidos los modelos recomendados para tu equipo (detecta la tarjeta NVIDIA) y el total que se va a descargar. Puedes cambiarlos ahí mismo; **solo se descargan los elegidos**. Después la app instala, sin pedir nada más:

- **Python 3.12 y sus paquetes**, con [uv](https://github.com/astral-sh/uv). Las librerías de CUDA solo se instalan si hay una GPU NVIDIA.
- **[Ollama](https://ollama.com)**, si no lo tenías, y los modelos que caben en tu equipo:

  | Equipo | Notas | Avisos y resúmenes | Whisper en directo / final |
  |---|---|---|---|
  | GPU NVIDIA con 11 GB o más | `qwen3:14b` | `qwen3:8b` | large-v3-turbo / large-v3 (GPU) |
  | GPU NVIDIA con 7-10 GB | `qwen3:8b` | `qwen3:4b` | large-v3-turbo / large-v3 (GPU) |
  | GPU con menos memoria | `qwen3:4b` | `qwen3:4b` | large-v3-turbo / large-v3-turbo (GPU) |
  | Sin GPU NVIDIA | `qwen3:4b` | `qwen3:4b` | small / medium (CPU) |

- **Whisper** (el de directo y, si la eliges, la segunda transcripción), los modelos para separar voces (sherpa-onnx) y `bge-m3` para buscar en tus notas.

Son unos 7 GB con los modelos ligeros y 23 GB con los mejores. Si algo falla, el botón **Reintentar** sigue donde se quedó; el registro está en `%APPDATA%\Bitakora\setup.log`.

**Cambiar de modelo:** en Ajustes eliges otro y guardas. Si no lo tienes, se descarga solo en segundo plano (un aviso muestra el progreso) y lo que lo necesite espera a que termine. Los modelos disponibles están en `backend/models.json`.

### Requisitos

| | Mínimo | Recomendado |
|---|---|---|
| Sistema | Windows 10 (1903 o posterior) u 11, 64 bits | Windows 11 |
| Tarjeta gráfica | Ninguna (funciona con el procesador) | NVIDIA con 12 GB o más (p. ej. RTX 3060 12 GB, RTX 4070); con 16 GB, los mejores modelos sin esperas |
| Memoria | 16 GB | 32 GB |
| Procesador | 4 núcleos modernos | 8 núcleos |
| Disco libre | 15 GB | 35 GB (unos 25 GB de modelos y ~250 MB de audio por hora de reunión, que se guarda 30 días) |
| Internet | Solo para instalar, actualizar y el calendario | |

- **Con GPU NVIDIA (8 GB o más):** la transcripción en directo va casi al momento y las notas de una reunión de una hora están en 1-3 minutos.
- **Sin GPU:** funciona, pero la transcripción en directo se retrasa y acierta menos, y las notas tardan varios minutos y salen más sencillas (modelo más pequeño). Sirve para reuniones sueltas, no para un día entero de llamadas.
- **Tarjetas AMD o Intel:** de momento no se usan para transcribir (Ollama sí puede usarlas para las notas).
- **Auriculares**, **Teams de escritorio** (el nuevo) para participantes y parar al colgar, y **Obsidian** (opcional) para ver las notas enlazadas.

### Actualizaciones

- La app busca una versión nueva en GitHub Releases a los 30 s de arrancar y cada 6 horas, y la descarga en segundo plano.
- Se instala al cerrar la app. También sale un aviso con **Reiniciar y actualizar**, que no reinicia si hay una reunión grabándose o se están escribiendo notas.
- Si la versión nueva necesita paquetes de Python nuevos, se instalan al arrancar (ventana «Actualizando Bitakora») antes de abrir la app.
- Reuniones, ajustes, notas y modelos se conservan. La descarga automática se desactiva en Ajustes → Comportamiento; entonces se actualiza ejecutando el instalador nuevo.

### Desde el código

Requisitos: Node 20 o superior. Python, Ollama y los modelos los instala la propia app la primera vez, igual que el instalador.

```powershell
cd app
npm install
npm run dev     # desarrollo con recarga en caliente
npm start       # compila la interfaz y abre la app
npm run dist    # genera el instalador en app/release
```

Si existe `backend/.venv`, la app usa ese Python en lugar del de `%LOCALAPPDATA%\Bitakora`.

Al cerrar la ventana, la app sigue en la bandeja del sistema para no perder la detección. Para salir del todo: icono de la bandeja → Salir.

### Botón flotante

Mientras hay una llamada de Teams o Meet, aparece una pastilla pequeña siempre visible: el logo y un botón (abajo a la derecha, se puede arrastrar y recuerda su sitio).

- **▶:** crea la reunión con el título del calendario o de la ventana de la llamada y empieza a transcribir, igual que el aviso de «Reunión detectada».
- **■:** para la transcripción (el logo se marca en rojo mientras graba; al pasar el ratón se ve el tiempo).

No quita el foco a la llamada al aparecer. Se desactiva en Ajustes → Comportamiento.

### Empezar a transcribir sola

En Ajustes → Llamadas y Teams, **«Empezar a transcribir sola al detectar una reunión»** (desactivado por defecto) hace lo mismo que pulsar «Tomar notas» en cuanto detecta una llamada de Teams, Zoom o Google Meet: crea la reunión con el título del calendario o de la ventana y empieza a transcribir, sin preguntar. Avisa con una notificación y abre la reunión.

- Solo con esas aplicaciones: si otra página del navegador usa el micrófono, sigue apareciendo el aviso de «Reunión detectada» para que decidas tú.
- Si paras a mano durante la llamada, no vuelve a empezar hasta la siguiente llamada.
- «Ignorar» en un aviso anterior también pausa el arranque automático durante 30 minutos.
- **Llamadas sin respuesta:** si llamas a alguien y no lo coge (Teams dice «no está disponible», salta el buzón, o en tres
  minutos el otro lado no dice nada), al colgar la grabación se descarta en vez de guardarse como reunión. Pasa también con
  grabaciones de menos de un minuto en las que no se dice nada. Nunca se descarta una reunión en la que has escrito notas.
  La campana avisa de lo descartado.

### Notificaciones (la campana)

Los avisos de la app ya no se quedan flotando sobre la página: van a la **campana** de arriba a la derecha, que cuenta los
nuevos (y se mueve cuando llega algo que pide atención: una llamada detectada, una sugerencia, un error). Al abrirla ves cada
aviso en detalle con sus botones («Tomar notas», «Abrir», «Seguir grabando»…), y se quitan uno a uno o con «Borrar todo». Se
guardan unos días; las llamadas detectadas, solo un par de horas. Las notificaciones de Windows siguen igual.

### Llamadas de Teams: detección, participantes y fin de la llamada

Con el micro silenciado, Teams suelta el micrófono y la llamada pasaba desapercibida. Ahora la app lee la ventana de la reunión de Teams con la accesibilidad de Windows (en local, sin permisos ni subtítulos):

- **Hay llamada** mientras la ventana tiene el botón «Salir»; aunque estés silenciado.
- **Al colgar** (el botón «Salir» desaparece 20 s) la transcripción se para sola y se escriben las notas. Compartir pantalla esconde la llamada unos segundos: ese margen evita que la transcripción se corte. Si en ese tiempo entras en otra llamada de Teams, la anterior se cierra en el acto.
- **Participantes:** los nombres de los mosaicos de vídeo se añaden a los asistentes de la reunión (salen en las notas, en *Personas* y ayudan a Whisper con los nombres).
- **Voces:** si se sabe quién estaba, solo se buscan las huellas de esas personas. En una llamada con una sola persona más y una sola voz, esa voz recibe su nombre y se guarda su huella.
- **Quién habla (como Granola):** durante la llamada se lee cada 2 s si Teams marca a alguien como «hablando», y al terminar cada voz recibe el nombre que Teams mostró mientras hablaba (si lo hizo en al menos 4 muestras y en el 60 % de ellas). Tiene prioridad sobre las huellas. En la versión de Teams probada (con pantalla compartida) no apareció esa marca, así que si en 5 minutos no la ve deja de buscarla; lo que Teams expone queda en `%APPDATA%\Bitakora\teams_probe.txt`. Se desactiva en Ajustes → Teams.
- **Aviso en el chat:** opcionalmente, al empezar a transcribir se escribe un mensaje en el chat de la reunión (texto configurable en Ajustes → Teams; desactivado por defecto).
- **Una llamada nueva justo después de una reunión** (un 1:1 que empieza dentro del margen del evento anterior) es una reunión aparte si la ventana de Teams tiene otro nombre.
- **Suspender el ordenador** para la transcripción (Ajustes → Comportamiento).

### Acceso directo y arranque con Windows

El instalador crea el acceso directo y, si lo dejas marcado en la bienvenida, la app arranca con Windows minimizada en la bandeja (`--hidden`). Se puede quitar en Configuración de Windows → Aplicaciones → Inicio.

Si la usas desde el código, `.\install-shortcuts.ps1` compila la interfaz y crea los dos accesos directos (escritorio e Inicio) apuntando a esa carpeta.

### Obsidian

El vault por defecto es `Documentos\Bitakora` (se elige en la bienvenida y se cambia en Ajustes). En Obsidian, ábrelo con *Abrir carpeta como vault*. Estructura:

```
Reuniones/2026/11/13/2026-11-13 1033 - X-Team Daily.md      ← una carpeta por año, mes y día
Transcripciones/2026/11/13/2026-11-13 1033 - X-Team Daily.md
Diario/2026/11/2026-11-13.md                                ← año y mes (un diario por día)
Notas del día/2026/11/2026-11-13.md
Reuniones recurrentes/X-Team Daily.md                       ← historial de cada reunión que se repite
Personas/ · Temas/                                          ← una nota por persona y por tema
```

Cada persona y cada tema tienen **una sola nota**: «CLS (Cumulative Layout Shift)», «cls» o «CLS e INP» se escriben en la nota `CLS`, y «Ana» o «Ana García» en la de «Ana García López» si es la única Ana. Los nombres unidos quedan como `aliases` de la nota; si quieres unir dos a mano, añade el nombre a los `aliases` de la que se queda.

**Qué es un tema y qué es una persona.** Un tema es algo que vuelve a salir (un sistema, un producto, un proyecto, una
práctica del equipo) con un nombre corto: se prefiere el tema general que ya existe («Tests», no «Tests de Browser»), y no se
crean temas para una PR, una tarea, un estado («Despliegues inminentes») o una frase. Una persona es un asistente (calendario o
Teams) o alguien mencionado con nombre y apellido; las salas («Meeting Room …») y los equipos («Sysops») no lo son, y un nombre
suelto que solo se oye en la conversación no crea nota (suelen ser palabras mal transcritas). En Ajustes → Obsidian puedes
apuntar temas o nombres que no quieres nunca en el vault.

**Orden automático.** Cada día (si no estás grabando) Bitakora ordena el vault: mueve a su carpeta lo que esté fuera de sitio, une personas y temas duplicados (también los que unes tú con `aliases`), quita notas vacías, placeholders («Persona 2») y lo que hayas marcado como ignorado, borra de las notas de personas y temas las líneas que apuntan a reuniones que ya no existen, arregla los enlaces, enlaza cada diario con el anterior y el siguiente que existan (no con fines de semana vacíos) y actualiza las páginas de reuniones recurrentes. Las llamadas repetidas con una persona tienen su página como «Llamadas con …», para no confundirse con su nota de persona. Una vez por semana, además, el modelo local agrupa temas que son lo mismo con otro nombre o que son un caso concreto de otro más general. Lo que se quita va a la papelera de Obsidian (`.trash`). Se desactiva o se lanza a mano en Ajustes → Obsidian y conocimiento → «Orden del vault».

**Grafo.** La pestaña **Grafo** dibuja el vault como el grafo de Obsidian: cada nota es un punto (color por carpeta, tamaño por
número de enlaces) y cada `[[enlace]]` una línea. Se mueve arrastrando el fondo, se acerca con la rueda, se recolocan los
puntos arrastrándolos, y al pasar por encima se resaltan sus enlaces. Un clic abre la reunión en la app (o la nota en
Obsidian). Arriba se buscan notas, y a la izquierda se ocultan carpetas, las transcripciones o las notas sin enlaces.

Cualquier otra nota que pongas en el vault (por ejemplo, documentación técnica en `Docs/`) cuenta como documentación para los avisos. Se reindexa cada 10 minutos y solo procesa los archivos que han cambiado. En Ajustes → «Otras carpetas a consultar» puedes añadir tus vaults actuales (por ejemplo `Knowledge`): se indexan solo para lectura y así los avisos en directo también encuentran lo que ya tienes.

### Calendario (Outlook y Google)

En Ajustes pulsa **Conectar Outlook**: se abre el navegador, inicias sesión con tu cuenta de Microsoft (de trabajo, de escuela o personal) y aceptas que Bitakora lea tu calendario. Es el único permiso que pide (`Calendars.Read`, delegado), y los eventos solo se guardan en tu ordenador.

- **Si tu empresa no deja aceptar el permiso** («Se necesita la aprobación del administrador»), un administrador de Microsoft 365 tiene que aprobar Bitakora una vez para toda la organización. Mientras tanto, usa la URL ICS.
- **URL ICS (sin iniciar sesión):** Outlook web → Configuración → Calendario → Calendarios compartidos → *Publicar un calendario* → copia el enlace ICS y pégalo en Ajustes → Opciones avanzadas. Algunas empresas tienen desactivada la publicación.
- **Google Calendar:** Google Calendar → Configuración → tu calendario → *Integrar el calendario* → **Dirección secreta en formato iCal**. Pégala en Ajustes → Calendario. No hay que iniciar sesión y los enlaces de Meet de cada evento se leen igual. Esa dirección da acceso de lectura a tu calendario: no la compartas. Se puede usar a la vez que Outlook; los eventos se juntan.
- **Si no se actualiza:** en «Próximamente», ↻ dice a qué hora se leyó el calendario por última vez y lo vuelve a leer al
  pulsarlo. Si Outlook no responde (sin red, VPN, la sesión caducada) se sigue viendo la última copia buena con un aviso del
  motivo, y se reintenta solo cada vez más espaciado (30 s, 1, 2, 5 y 10 min). Antes, un fallo de red dejaba el calendario
  sin refrescar y la app esperando. Las reuniones rechazadas y las salas no salen.
- **Registro propio de la organización:** si tu empresa prefiere usar su propia app de Entra ID, en Opciones avanzadas se pone su Client ID y su tenant (cliente público con redirect `http://localhost` y permiso delegado `Calendars.Read`).

## Calidad de la transcripción

- **En directo**, Whisper turbo transcribe fragmentos de 2-5 s para que veas el texto al momento y para los avisos de temas ya tratados.
- **Al colgar**, se vuelve a transcribir el audio guardado de cada pista con `large-v3`. Cada ventana de 30 s recibe como contexto el texto anterior y el glosario (como `hotwords`). Esa transcripción final sustituye a la de directo, que se conserva para comparar.
- **Limpieza de la transcripción final:** se descartan los ecos del micrófono, se colapsan las repeticiones inventadas y se unen los fragmentos en turnos de palabra.
- **Corrección de términos:** solo cambia un término si la forma correcta ya está en el glosario.
- **Audio:** se guarda en `%APPDATA%\Bitakora\audio` y se borra a los 30 días (configurable).

### Quién habla

- La pista del sistema (todos los demás participantes) se separa por voces con `sherpa-onnx`, en local: segmentación pyannote + huellas de voz wespeaker. Los modelos están en `%APPDATA%\Bitakora\models`.
- En el panel de transcripción aparecen las voces («Persona 1», «Persona 2»…). Con ▶ escuchas una muestra de cada una y con ✎ le pones nombre.
- Al nombrar una voz se guarda su huella: en las siguientes reuniones se reconoce sola. El umbral es alto (0,95) y además la huella tiene que ganar a la segunda más parecida por 0,03: el códec de Teams hace que voces distintas se parezcan (una persona distinta llegó a 0,931), mientras que las coincidencias reales dan 0,98 o más. Mejor dejar una voz sin nombre que poner uno equivocado.
- Al nombrar una voz, las notas ya escritas sustituyen «Persona N» por el nombre. Si el nombre está mal, bórralo (✎ y dejar el campo vacío): la voz vuelve a «Persona N» también en las notas.

### Audio y chat

- **Audio:** en el panel de transcripción hay un reproductor. Al hacer clic en una frase, el audio salta a ese momento.
- **Transcripción:** buscar dentro de ella, copiarla entera (⧉) y borrar un fragmento (✕ al pasar el ratón; también se quita de Obsidian).
- **Preguntar:** desde la barra lateral pregunta sobre todas tus reuniones y documentación. Busca en notas, temas, documentos y transcripciones, y también tiene en cuenta la lista de reuniones recientes y las tareas abiertas. Desde una reunión puede preguntar solo sobre ella, con sus notas y la transcripción completa. Las respuestas citan las fuentes [n] y enlazan a la reunión o a la nota.
- **Ámbitos del chat:** Todo, Esta reunión, una **Persona** (todas las reuniones con ella), un **Tema** o varias **Reuniones** marcadas a mano.
- **Recetas:** preguntas guardadas que se lanzan escribiendo «/» en el chat (o desde los botones del chat vacío). Se editan en Ajustes → Chat.

### Notas: plantillas, perfil, fuentes, correo y preparación

- **Plantillas:** General, Daily / seguimiento, 1:1, Cliente / externa, Revisión técnica / diseño, Planificación / sprint y Entrevista. Solo cambian cómo se organizan las notas; las reglas comunes (términos técnicos, nombres, próximos pasos, discreción) se aplican siempre. Cada reunión elige la suya en el selector junto a las pestañas (si ya tiene notas, se vuelven a escribir). La plantilla por defecto y las tuyas propias, en Ajustes → Notas.
- **Sobre ti:** un texto con tu puesto y tus proyectos que orienta las notas, los resúmenes previos, los correos y el chat.
- **De dónde sale cada punto:** cada viñeta de las notas lleva el minuto de la transcripción del que sale; al pulsarlo se abre la transcripción en esa frase. En Obsidian esas marcas no se escriben. Se desactiva en Ajustes → Notas.
- **Correo de seguimiento:** al terminar se redacta un borrador para los asistentes (pestaña ✉ Correo), que se puede editar, copiar o abrir en el programa de correo.
- **Reunión recurrente:** si la reunión se repite (misma serie del calendario o mismo título, p. ej. «X-Team Daily»), arriba de la nota sale «↻ Reunión recurrente» con las anteriores: fecha, resumen y lo que quedó pendiente; un clic abre cada una. En Obsidian, cada serie tiene su página en `Reuniones recurrentes/`.
- **Antes de la reunión:** con ✦ en «Próximamente», o al abrir la nota de una reunión que aún no ha empezado, sale un resumen de 2-4 puntos de lo que se habló la última vez con esas personas o en esa misma reunión recurrente. Se preparan solos para las reuniones de las próximas 12 horas cuando la app está libre.
- **Discreción:** las notas, el resumen, los temas, el diario y el correo omiten lo personal y las críticas a personas.

### Sincronización con Obsidian (en los dos sentidos)

- **Cómo detecta tus cambios:** la app guarda una huella de cada archivo que escribe (notas, transcripciones, diarios y resúmenes mensuales) y comprueba el vault cada 30 s. Si un archivo ya no coincide con esa huella, es que lo has editado en Obsidian.
- **Notas de reunión editadas en Obsidian:** tus cambios se importan a la app (título, resumen, decisiones, notas y tareas marcadas `- [x]`). Las propiedades y etiquetas que añadas se conservan siempre, y las secciones `##` propias que añadas dentro de «Notas», también.
- **Cambios desde la app:** marcar tareas, renombrar o nombrar voces importa primero lo que hayas editado y después reescribe la nota con todo. Si editas lo mismo en los dos sitios a la vez, la app carga tu versión de Obsidian y te avisa, en lugar de pisarla.
- **Regenerar notas:** se reemplazan las notas a propósito. Si las habías editado en Obsidian, la app te avisa antes y guarda una copia en `%APPDATA%\Bitakora\obsidian_backups`.
- **Diarios:** si editas uno en Obsidian, se importa y deja de regenerarse solo. «Regenerar» lo reemplaza, guardando una copia.
- **Transcripciones:** si editas una, no se reescribe sin guardar copia.
- **Renombrar o mover una nota en Obsidian:** la app la vuelve a encontrar por su `id`.
- **Borrar una nota en Obsidian:** la app no la vuelve a crear salvo que regeneres las notas.

### Hoy (notas del día)

- **TODO:**
  - Cada día empieza con las tareas que quedaron pendientes del último día; las marcadas se quedan en el historial de ese día.
  - Las tareas arrastradas indican desde cuándo vienen.
- **Notas:** texto libre del día, guardado automáticamente.
- **Al acabar el día** (pasada la medianoche, o al abrir la app si estaba cerrada; también con «Guardar ahora en Obsidian»):
  - El modelo local revisa las notas y añade lo relevante (decisiones, datos técnicos, soluciones, aprendizajes) a la nota del tema correspondiente en `Temas/`, reutilizando los temas existentes, con la fecha y un enlace.
  - Lo trivial y los recordatorios se descartan.
  - Las notas originales y las tareas se guardan en `Notas del día/AAAA/MM/AAAA-MM-DD.md`.
  - Si cambias las notas de un día ya guardado, se vuelven a procesar sin duplicar nada.

### Diario

- **📓 Diario** (en la barra lateral) muestra una página por día con:
  - un resumen general;
  - lo esencial de cada reunión;
  - las decisiones;
  - lo pendiente, agrupado por persona;
  - los riesgos o temas que se repiten.
- Con las flechas ‹ › saltas entre los días que tuvieron reuniones.
- Se regenera solo cuando terminan las notas de una reunión de ese día, o cuando pones nombre a una voz. También se puede regenerar a mano.
- Se guarda en Obsidian en `Diario/AAAA/MM/AAAA-MM-DD.md`, con enlaces al diario anterior y siguiente que existan y a cada reunión. El chat lo usa como fuente; los avisos en directo, no (apuntan a la reunión original).
- **Resumen mensual:** arriba del Diario, la pestaña **Mes** cuenta el mes como una historia a partir de sus diarios: «El hilo conductor» (lo que marcó el mes), de 3 a 6 secciones por tema en prosa (qué pasó, qué se decidió y cómo queda) y un cierre «En pocas palabras». Se escribe solo al empezar el mes siguiente; el del mes en curso, o uno anterior, se genera a mano con «Generar». Si después cambian diarios de ese mes, avisa para regenerarlo. Se guarda en `Diario/AAAA/MM/Resumen de <mes> AAAA.md`; si lo editas en Obsidian, ya no se reescribe solo.

### Medir la precisión (WER)

```powershell
cd backend
.\.venv\Scripts\python.exe eval_wer.py export <id_reunión> 12:00 17:00   # crea un .txt en %APPDATA%\Bitakora\eval
# corrige ese .txt a mano para que diga exactamente lo que se habló
.\.venv\Scripts\python.exe eval_wer.py run <ruta_del_txt>
```

Compara la transcripción en directo, la final guardada y varias configuraciones (turbo, large-v3, sin glosario, por lotes). Para cada una muestra el % de palabras erróneas y los errores más repetidos. El id de la reunión es el que aparece en la URL de la API o en `GET /meetings`.

## Consejos

- Usa **auriculares**: si no, el micro capta los altavoces. La app descarta los ecos duplicados, pero con cascos la transcripción sale más limpia.
- La detección en el navegador depende de que la pestaña de Meet esté en primer plano. Si no lo está, aparece un aviso genérico («Navegador»).
- Mientras grabas, Whisper (unos 2 GB) y `qwen3:8b` comparten la GPU. Al terminar, Whisper se descarga de la GPU para dejar sitio a `qwen3:14b`.
