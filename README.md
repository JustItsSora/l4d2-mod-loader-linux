# L4D2 Mod Loader - Versus

> **Port para Linux.** Este repositorio es la adaptacion para Linux del
> proyecto original **L4D2 Mod Loader - Versus** de **Tokyossz**
> (<https://github.com/SOYmenchowey/l4d2-loader-mod-versus>), publicado para
> Windows. Aqui se anaden el lanzador `run-linux.sh` (Debian/Ubuntu/MX, Fedora,
> Arch, openSUSE y distros inmutables como Bazzite), la entrada de menu
> `.desktop`, los hooks de PyInstaller para Linux, la deteccion de Steam
> Flatpak y de bibliotecas en discos montados, y el detector de Workshop en
> `steamapps/workshop/content/550`.
> Ver `NOTICE.md` para el detalle de autoria y licencia.

**Version actual: 2.4.0.** La version aparece en la interfaz y en el reporte de diagnostico copiado para identificar cada entrega.

## Novedades de 2.4.0

* Recupera modpacks después de reinstalar el juego y evita montajes duplicados.
* Los fondos del menú se cargan mediante VPK prioritario y llenan la pantalla; se pueden reparar tras una verificación de Steam.
* Sprays de cualquier dimensión en formatos VTF compatibles, ajuste al área cuadrada del decal, fotogramas alineados y mipmaps completos.
* Autoactualización con descarga reintentable, validación SHA-256 cuando GitHub publica el digest, copias de seguridad renovadas, reinicio y comprobación de dependencias.
* Lanzadores para MX Linux (Python 3.11/3.13) y Bazzite mediante Distrobox.

## Novedades de 2.3.1: auto-actualizador sin depender de la API

* Si la API de GitHub rechaza la consulta (la cuota anónima se agota con facilidad en IPs compartidas), el auto-actualizador ya no responde «La release no tiene un archivo para Linux»: deduce la URL de `l4d2-loader-linux-X.Y.zip` a partir de la versión de la release y lo descarga igualmente.
* La 2.3 y anteriores no traen este arreglo: si tu cuota está agotada, baja el zip de la release a mano (o `git pull`) esa primera vez.

## Novedades de 2.3: sprays y fondo del menú que sí se ven

* **Ruta correcta**: el fondo del menú y los sprays se escribían en `<juego>/materials/...`, una carpeta que el juego no monta (solo lee `left4dead2/`, la de `gameinfo.txt`), por eso no se veían. Ahora van a `left4dead2/materials/...`; al restaurar se limpia también la ubicación antigua.
* **Fondo del menú más seguro**: antes de apartar los vídeos `.bik` se copian y se verifican por hash; el estado se guarda antes de tocar el juego y, si algo falla, se deshace solo. «Restaurar original» devuelve los vídeos y deja el registro sin entradas pendientes.
* **VTF y GIF**: el VTF se valida antes de copiarlo (versiones 7.0 a 7.2; BGRA8888, RGBA8888, DXT1 y DXT5; sin cubemaps ni texturas 3D; completo). Acepta cualquier dimensión de origen: si es necesario se adapta la textura a un tamaño compatible con L4D2, conservando su proporción y fotogramas y respetando los 512 KB de salida. Al equipar, se adapta a la resolución nativa 128×128 de los sprays de Valve; la biblioteca conserva su resolución de origen compatible. Si un addon reduce la textura base de los decals, se monta un pequeño VPK con la textura original de escala. Las texturas reconstruidas incluyen todos los niveles mipmap para evitar corrupción visual; los VTF estáticos reconstruidos usan BGRA8888. Si no es válido no se escribe nada en el juego. Los sprays estáticos ya no se invierten verticalmente (corrige lo indicado en la 2.2): el VTF guarda las filas de arriba abajo.
* **Restaurar original** también retira el fondo del menú, el spray equipado y los cambios del loader en `autoexec.cfg`.
* **Scripts**: `run-linux.sh` comprueba `flet` y `Pillow` en cada arranque y los instala desde `requirements.txt` si faltan; `install-bazzite.sh` ya no oculta fallos de `dnf` ni de `pip` y verifica que la app importa sus dependencias.
* **Auto-actualizador**: conserva el permiso de ejecución de los `.sh` (ver «Actualizar»).

## Novedades de 2.2: VTF y GIF en sprays

* El selector de sprays acepta archivos **VTF** (por ejemplo `rei.vtf`): se valida la cabecera, se guarda tal cual y se copia al juego sin reconvertirlo, conservando sus fotogramas y compresión.
* Acepta **GIF animados**: se convierten a VTF animado de hasta 8 fotogramas con DXT1/DXT5, dentro del límite de 512 KB de L4D2.
* Los sprites estáticos ahora se escriben invertidos verticalmente, como espera el formato VTF.

## Novedades de 2.1: fondo del menú

* **Fondo del menú**: elige hasta 5 imágenes y pulsa «Instalar fondo». El loader recorta la imagen al formato 4:3 o 16:9 para llenar la pantalla, genera las texturas VTF y las empaqueta en un VPK con prioridad en `gameinfo.txt`. Se apartan los vídeos `media/l4d2_background0X.bik` originales a una copia de seguridad. Si Steam repone los vídeos o elimina la ruta de carga, pulsa «Reparar fondo». «Restaurar original» devuelve los vídeos y borra solo los archivos creados por el loader. Requiere L4D2 cerrado y reiniciar el juego para ver el cambio.
* Se conservan todas las funciones de la 2.0 (sprays, mira/glows/binds y CLI).

## Novedades de 2.0: funciones de EITOX en Linux

Esta versión reimplementa de forma libre las funciones documentadas de **EITOX 0.6.0-beta.1** (un proyecto de código privado) dentro del loader:

* **Sprays**: crea un spray de 256x256 desde una imagen, con opción de quitar el fondo, añadir texto y marco. Se guardan en `~/.local/share/L4D2ModLoader/sprays` y «Equipar» genera el `.vtf`/`.vmt` en `materials/vgui/logos/custom` y escribe `cl_logofile` en un bloque gestionado de `autoexec.cfg`. Requiere el juego cerrado; el VTF nunca supera los 512 KB que exige L4D2.
* **Mira, glows y binds**: ajusta color/grosor/opacidad de la mira, presets de glows y líneas `bind "t" "impulse 201"` desde un bloque gestionado. El resto de tu `autoexec.cfg` se conserva y «Restaurar autoexec» lo devuelve byte a byte.
* **CLI compatible**: `python eitox_cli.py detect | diagnose | library | versus`, con `versus --activate-enabled`, `--activate-compatible` y `--deactivate`.
* **Dependencia nueva**: `Pillow` para procesar imágenes; incluida en `requirements.txt` y en el ejecutable.

## Cambios en 1.5

* La restauración también revierte `addonlist.txt` y conserva los valores originales si algún archivo no se puede escribir.
* El auto-actualizador exige una copia de seguridad válida antes de reemplazar archivos y revierte una actualización parcial si falla la copia.
* Un `addon_id_aliases.json` corrupto o un marcador de propiedad ilegible ya no impiden detectar los addons.
* Se retiran los glows heredados aunque solo quede uno de sus dos artefactos.
* El cierre de la ventana cancela las tareas en curso y la reiniciación cierra correctamente la instancia anterior.
* Correcciones en `run-linux.sh` (instalación de pip en distros con PEP 668), rutas con espacios en los `.desktop` y desactivación de UPX en el binario Linux.

Herramienta para gestionar addons de **Left 4 Dead 2** sin mover archivos a mano ni editar `gameinfo.txt` manualmente.

Selecciona tus mods para Versus, activa la configuración y pulsa **JUGAR**.

## Vista previa

| Mods | Quitar addons |
| --- | --- |
| ![Vista de mods](assets/screenshots/mods.png) | ![Modal para quitar addons](assets/screenshots/remove-addons.png) |

| Diagnóstico |
| --- |
| ![Diagnóstico del loader](assets/screenshots/diagnostics.png) |

## Características

* **Explorador de addons del Workshop**: muestra títulos, descripciones e imágenes de preview usando la API pública de Steam con caché local.
* **Activar y quitar mods**: gestiona `gameinfo.txt` mediante `SearchPaths` y crea copias administradas en `mods/<id>/pak01_dir.vpk`.
* **Activación acumulativa**: al habilitar addons sueltos se conservan los que ya estaban activos.
* **Modpacks exclusivos**: al aplicar un preset quedan activos solo los addons de ese modpack; los demás addons del loader se quitan (sin dependencias ni mods extra). Se guarda la configuración anterior en «Última config».
* **Detección de modpacks**: un VPK local que ya incluye varios mods del Workshop se marca como **PACK**; el loader compara el contenido del pack con el de cada addon del Workshop y sabe cuáles trae dentro.
* **Un pack, solo sus mods**: al activar un pack se excluyen de la selección los mods que ya trae dentro y se desactivan (copias del loader y `addonlist.txt`), para que el juego no cargue el mismo contenido dos veces.
* **Categorías automáticas**: Skins, Armas, Sonido, UI, VScripts y Otros.
* **Favoritos y presets (modpacks)**: guarda combinaciones de addons para reutilizarlas rápido.
* **Dependencias sugeridas**: detecta posibles requisitos entre addons y evita ciclos.
* **Ruta manual de L4D2**: permite seleccionar la carpeta del juego o una Steam Library si Steam está en otro disco.
* **Visión de infectado**: permite quitar o restaurar el tinte naranja/azul.
* **Restauración segura**: revierte los cambios hechos por el loader y conserva archivos o ediciones externas.
* **Detección de Workshop**: lee `left4dead2/addons/workshop` y también `steamapps/workshop/content/550`; el watcher detecta cambios sin reiniciar la app.
* **Bloqueo con juego abierto**: evita modificar archivos mientras Left 4 Dead 2 está ejecutándose.
* **Sprays, fondo del menú y herramientas EITOX**: crea y equipa sprays (PNG, VTF o GIF), cambia el fondo del menú y ajusta mira, glows y binds sin perder tus comandos (ver secciones 2.0 a 2.3).
* **CLI**: utilidades de línea de comandos para detectar el juego, diagnosticar, listar mods y gestionar la carga Versus.
* **Auto-actualizador**: al arrancar consulta las releases de GitHub y avisa en la barra lateral cuando hay una version nueva. **Solo funciona al ejecutar desde código fuente** (no en el `.exe`/binario compilado, donde el botón abre la release en el navegador): descarga el zip de la release, guarda una copia de los archivos actuales en `.backup-previous`, los reemplaza y pide reiniciar. Si no puede crear la copia o falla la escritura, aborta sin dejar una instalación a medias. No toca el entorno virtual (`.venv`), la configuracion del usuario ni el juego.

## Compilar para Linux (opcional)

Cada release trae el ejecutable ya compilado. Para compilarlo tu mismo:

```bash
./build-linux.sh
```

El script crea el entorno virtual, instala `flet[desktop]` y `pyinstaller`, pasa los tests y genera `dist/L4D2 Mod Loader` (un unico archivo). Tambien se puede a mano:

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python -m PyInstaller --noconfirm --clean L4D2_Mod_Loader.spec
```

Notas del build: el cliente de Flet se incrusta en el binario, asi que no hace
falta descargarlo al usar la app. En Linux el cliente vive en
`flet/lib/libapp.so` (no en `data/app.so` como en Windows) y el ejecutable
`flet` debe conservar el permiso de ejecucion dentro del bundle.

## Requisitos

Para usar el `.exe`:

* Windows.
* Left 4 Dead 2 instalado mediante Steam.

Para correr el código fuente:

* Windows o Linux (ver la sección [Linux](#linux)).
* Python 3.10 o superior.
* Dependencias de `requirements.txt`.

### Linux

#### Opción A: Bazzite / SteamOS / Fedora Atomic (Silverblue, Kinoite, Aurora)

En distros con sistema de archivos inmutable, usa el instalador automatizado de un solo comando:

```bash
chmod +x install-bazzite.sh
./install-bazzite.sh
```

El script se encarga de todo sin tocar el sistema base:
1. Crea un contenedor Distrobox (`l4d2-loader`) con Fedora.
2. Instala Python, GTK3, mpv y utilidades en el contenedor.
3. Prepara el entorno virtual con Flet.
4. Genera el lanzador `launch-bazzite.sh` (con soporte para Wayland/X11 y `distrobox-host-exec` para lanzar Steam).
5. Crea el acceso directo en tu menú de aplicaciones ("L4D2 Mod Loader").

Luego puedes lanzarlo desde el menú o con `./launch-bazzite.sh`.

#### Opción B: Debian / Ubuntu / Mint / Arch / Fedora normal

```bash
chmod +x run-linux.sh
./run-linux.sh
```

`run-linux.sh` detecta si estás en Bazzite y te ofrecerá ejecutar el instalador automáticamente. En distros estándar, crea el venv y te indicará si falta algún paquete:

* **Debian / Ubuntu / MX**: `sudo apt install python3-venv libgtk-3-0 libmpv2 xclip wl-clipboard xdg-utils`
* **Fedora**: `sudo dnf install python3 gtk3 mpv-libs wl-clipboard xclip xdg-utils` (`mpv-libs` viene de RPM Fusion Free si no está en tus repos).
* **Arch / Manjaro**: `sudo pacman -S gtk3 mpv xclip wl-clipboard xdg-utils`

Para agregar el icono a tu menú de aplicaciones:
```bash
./install-desktop.sh
```

Detalles:

* Detecta Steam en `~/.local/share/Steam`, `~/.steam/steam`, Flatpak (incluido el `data/Steam` del sandbox de Bazzite/Nobara/SteamOS) y Snap, y lee `libraryfolders.vdf` (de `steamapps/` y de `config/`) para otras bibliotecas.
* También busca bibliotecas de Steam en discos montados (`/run/media/<usuario>/...`, `/var/mnt`, `/mnt`, `/media`), típicos de Bazzite y Steam Deck.
* Datos y caché en `~/.local/share/L4D2ModLoader`.
* El estado de «juego abierto» se comprueba leyendo `/proc`.
* Si Steam está en otra ruta, usa **Buscar ruta**.
* Para generar un binario: `pip install -r requirements.txt && pyinstaller --clean --noconfirm L4D2_Mod_Loader.spec`.

## Uso

Si tienes el ejecutable, abre `L4D2 Mod Loader.exe`.

Si Left 4 Dead 2 está instalado dentro de `Program Files`, puede ser necesario ejecutar la app como administrador para permitir cambios en `gameinfo.txt`.

Si la app no detecta tu instalación, usa **Buscar ruta** y selecciona una de estas opciones:

* `...\steamapps\common\Left 4 Dead 2`
* `...\steamapps\common\Left 4 Dead 2\left4dead2`
* una carpeta `SteamLibrary`
* la carpeta `addons` o `workshop` del juego

## Ejecutar desde código fuente

```bash
git clone https://github.com/JustItsSora/l4d2-mod-loader-linux.git
cd l4d2-mod-loader-linux
```

En Linux lanza `./run-linux.sh`: crea `.venv`, instala `requirements.txt` y arranca la app (en Bazzite, `./install-bazzite.sh`; ver [Linux](#linux)). En Windows:

```bash
pip install -r requirements.txt
python main.py
```

## Actualizar

* **Desde la app (código fuente)**: al arrancar consulta la última release de GitHub. Si hay una versión nueva aparece un aviso y el botón de la barra lateral pasa a «Actualización X.Y»: púlsalo, revisa las notas y elige «Actualizar ahora»; al terminar pulsa «Reiniciar». Descarga `l4d2-loader-linux-*.zip`, guarda tus archivos actuales en `.backup-previous` y los reemplaza sin tocar `.venv`, tu configuración ni el juego.
* **Ejecutable compilado**: no se actualiza en sitio; el botón abre la página de la release. Baja `l4d2-loader-linux-vX.Y.tar.gz`, descomprime y ejecuta `L4D2 Mod Loader`.
* **A mano**: `git pull` (o descomprime el zip de la release sobre la carpeta) y lanza `./run-linux.sh`, que instala las dependencias nuevas si faltan.
* Si tras actualizar **desde la 2.2** sin reiniciar desde la app `./run-linux.sh` da «Permission denied», ejecuta `chmod +x *.sh` una vez: el actualizador de la 2.2 no conservaba el permiso de ejecución (desde la 2.3 sí, y la app lo repara al arrancar).
* Si la consulta a la API de GitHub falla por límite de cuota, desde la 2.3.1 la app deduce el zip a partir de la versión de la release y actualiza igualmente.

## Compilar el `.exe`

```bash
pip install -r requirements.txt
pyinstaller --clean --noconfirm "L4D2_Mod_Loader.spec"
```

El ejecutable generado aparecerá en `dist/`.

La compilación incluye el cliente de escritorio de Flet. Puede descargarlo la primera vez al compilar; el `.exe` distribuido no necesita descargar ese cliente al abrirse. Los metadatos e imágenes de Steam sí pueden requerir Internet.

El repositorio no incluye el `.exe` generado. `dist/`, `build/`, `.flet/`, logs, cachés y archivos `.zip` locales están ignorados por Git.

## Glows

Desde la 1.2 el loader ya no crea ni edita glows, para que no pisen los de los modpacks. Si una versión anterior los dejó aplicados (`left4dead2/cfg/l4d2_mod_loader_glows.cfg` y su bloque en `autoexec.cfg`), el loader los retira solo la próxima vez que abre con el juego cerrado. No toca nada de `autoexec.cfg` que no haya escrito él.

## Restauración

**Restaurar original** devuelve `gameinfo.txt`, visión de infectado y copias de mods al estado anterior al loader (y retira cualquier glow heredado de versiones anteriores). También devuelve los vídeos originales del menú y quita el fondo personalizado, desequipa el spray y revierte los cambios del loader en `autoexec.cfg` (mira, binds y spray).

Si otra herramienta o el usuario modificó `gameinfo.txt` después, el loader conserva esos cambios externos y solo retira sus propias entradas administradas.

## Notas

* El programa crea backups automáticos antes de modificar `gameinfo.txt`.
* Los addons de tipo VSCRIPT pueden no funcionar correctamente mediante este método de activación.
* La información del Workshop puede requerir conexión a Internet si no está en caché.
* Cierra Left 4 Dead 2 antes de activar, quitar o restaurar mods.

## Créditos

Proyecto original: **Tokyossz** (<https://github.com/SOYmenchowey/l4d2-loader-mod-versus>).
Port para Linux y adaptaciones: **JustItsSora**.

El repositorio original se publico sin declaracion de licencia, por lo que el
codigo heredado mantiene los derechos de autor de su autor. Las contribuciones
propias de este repositorio (port para Linux, deteccion de packs y gestion de
`addonlist.txt`) se publican bajo MIT; consulta `LICENSE` y `NOTICE.md` para el
detalle.

## Licencia

`LICENSE` (MIT, solo para las contribuciones de este repositorio) y `NOTICE.md`
(autoria y alcance).
