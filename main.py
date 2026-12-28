import asyncio
import glob
import json
import os
import tempfile
import time

import flet as ft

import l4d2_core as core
import l4d2_detail_panel
import l4d2_diagnostics as diagnostics
import l4d2_glows
import l4d2_menu
import l4d2_sidebar
import l4d2_sprays
import l4d2_state
import l4d2_tools
import l4d2_ui as ui
import l4d2_updater
from l4d2_platform import (
    data_base,
    open_target,
    pick_directory_native,
    pick_files_native,
)
from l4d2_app_config import (
    APP_VERSION,
    DEFAULT_WINDOW_WIDTH,
    cfg_path as _cfg_path,
    dbg,
    debug_log,
    window_geometry,
)
from l4d2_clipboard import copy_text_to_clipboard_async as copy_text_to_clipboard
from l4d2_controls import (
    ModRow,
    dialog_row,
    make_pane,
    pane_clear,
    pane_set_img,
)
from l4d2_dialogs import (
    confirm_dialog_content,
    count_badge,
    dialog_shell,
    modal_header,
    enable_dialog_content,
    progress_dialog_content,
)
from l4d2_theme import (
    ACCENT,
    ACCENT_SOFT,
    AMBER,
    AMBER_SOFT,
    BG,
    BORDER,
    CATEGORIES,
    CHECK_MARK,
    CROSS_MARK,
    DANGER,
    DANGER_SOFT,
    ICONO,
    L4D2_BACKGROUND,
    SURFACE,
    SURFACE_2,
    TEXT,
    TEXT_DIM,
    TIKTOK_URL,
    WARN_MARK,
)


def _quant(n, singular, plural):
    return "%d %s" % (n, singular if n == 1 else plural)


def restore_all_changes(game, log):
    """Deshace todo lo que el loader cambia en el juego; un fallo no detiene los demas pasos."""
    ok = True
    for label, step in (("gameinfo y mods", core.restore),
                        ("fondo del menú", l4d2_menu.restore),
                        ("spray", l4d2_sprays.uninstall_spray),
                        ("autoexec.cfg", l4d2_tools.restore)):  # al final: devuelve el autoexec original
        try:
            ok = bool(step(game, log)) and ok
        except Exception as ex:
            log("[!] Fallo al restaurar %s: %r" % (label, ex))
            ok = False
    return ok


def main(page: ft.Page):
    page.title = "L4D2 Mod Loader"
    page.bgcolor = BG
    page.padding = 0
    try:
        if not page.web:
            for name, value in window_geometry().items():
                setattr(page.window, name, value)
            page.window.resizable = True
            page.window.maximizable = True
            page.window.prevent_close = True
            if os.path.isfile(ICONO):
                page.window.icon = ICONO
    except Exception:
        pass
    page.fonts = {}
    page.theme = ft.Theme(font_family="Segoe UI")

    state = l4d2_state.create_initial_state(_cfg_path)
    startup_warning = None
    folder_picker = ft.FilePicker()
    try:
        page.services.append(folder_picker)
    except Exception:
        pass

    def track_task(future):
        state["_tasks"].add(future)
        future.add_done_callback(lambda done: state["_tasks"].discard(done))
        return future

    def ui_later(delay, fn):
        async def _t():
            await asyncio.sleep(delay)
            if state["_closing"]:
                return
            try:
                fn()
            except Exception as ex:
                dbg("ui_later ERR %r" % ex)
        try:
            return track_task(page.run_task(_t))
        except Exception:
            return None

    def safe_update():
        try:
            page.update()
        except Exception:
            pass

    dialogs = {}
    closing_dialogs = set()

    def show_dlg(dlg):
        dialogs[id(dlg.content)] = dlg
        on_dismiss = dlg.on_dismiss

        def dismissed(e):
            dialogs.pop(id(dlg.content), None)
            closing_dialogs.discard(id(dlg.content))
            if on_dismiss:
                on_dismiss(e)

        dlg.on_dismiss = dismissed
        if hasattr(page, "open"):
            page.open(dlg)
        elif hasattr(page, "show_dialog"):
            page.show_dialog(dlg)

    def close_dlg(dlg):
        if dlg is None:
            return
        dialogs.pop(id(dlg.content), None)
        closing_dialogs.discard(id(dlg.content))
        dlg.open = False
        try:
            dlg.update()
        except Exception:
            safe_update()

    def animate_display(cnt):
        dbg("dialog in")
        def _in():
            if id(cnt) not in dialogs or id(cnt) in closing_dialogs:
                return
            cnt.scale = 1.0
            cnt.opacity = 1.0
            try:
                page.update()
            except Exception as ex:
                dbg("dialog in ERR %r" % ex)
        if ui_later(0.04, _in) is None:
            _in()

    def close_dialog_anim(cnt, pane=None):
        dlg = dialogs.get(id(cnt))
        if dlg is None or id(cnt) in closing_dialogs:
            return
        closing_dialogs.add(id(cnt))
        if pane:
            pane["generation"] = pane.get("generation", 0) + 1
            pane["current_id"] = None
        dbg("dialog out")
        cnt.opacity = 0.0
        cnt.scale = 0.96
        try:
            page.update()
        except Exception as ex:
            dbg("dialog out ERR %r" % ex)

        def _c():
            close_dlg(dlg)
            dbg("dialog closed")

        if ui_later(0.16, _c) is None:
            _c()

    def get_addon(aid):
        return next((a for a in state["addons"] if a["id"] == aid), None)

    def effective_deps(aid):
        if aid in state["deps"]:
            return [d for d in state["deps"][aid] if d]
        a = get_addon(aid)
        return list(a.get("auto_deps") or []) if a else []

    def deps_map_all():
        d = {}
        for a in state["addons"]:
            x = effective_deps(a["id"])
            if x:
                d[a["id"]] = x
        return d

    def save_config_file(name, data):
        try:
            return bool(core.save_json(_cfg_path(name), data))
        except Exception as ex:
            dbg("save %s ERR %r" % (name, ex))
            return False

    def save_favs():
        return save_config_file("favs.json", sorted(state["favs"]))

    async def save_last_config_async(reason, l4d2):
        try:
            ids = sorted(await asyncio.to_thread(core.currently_enabled, l4d2))
            config = {"ids": ids, "saved_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                      "reason": reason}
            ok = await asyncio.to_thread(save_config_file, "last_config.json", config)
        except Exception as ex:
            dbg("last config ERR %r" % ex)
            ok = False
        if ok:
            state["last_config"] = config
        elif not state["_closing"]:
            notify("No se pudo guardar la configuración anterior.", "warn")
        return ok

    def toggle_fav(addon):
        previous = set(state["favs"])
        if addon["id"] in state["favs"]:
            state["favs"].discard(addon["id"])
        else:
            state["favs"].add(addon["id"])
        if not save_favs():
            state["favs"] = previous
            notify("No se pudieron guardar los favoritos.", "err")
        refresh_list()

    def deps_sin_uso(removed_ids):
        keep = set(state["active_ids"]) - set(removed_ids)
        removed = set(removed_ids)
        extra = set()
        for i in removed:
            for d in effective_deps(i):
                if d in keep:
                    still_needed = any(d in effective_deps(r) for r in keep)
                    if not still_needed:
                        extra.add(d)
        return sorted(extra)

    MAX_TOASTS = 3
    toasts_column = ft.Column(spacing=6, tight=True)
    toast_wrapper = ft.Container(
        bottom=22, left=0, right=0,
        content=ft.Row([toasts_column],
                       alignment=ft.MainAxisAlignment.CENTER),
        visible=False,
    )
    modal_wrap = ft.Container(
        top=0, bottom=0, left=0, right=0, visible=False,
        content=ft.Container(expand=True),
    )
    _modal_card = [None]

    def show_card(card):
        _modal_card[0] = card
        barrier = ft.Container(expand=True, bgcolor="#6B000000",
                               on_click=lambda e: hide_card())
        holder = ft.Container(
            top=0, bottom=0, left=0, right=0,
            content=ft.Row([card], expand=True,
                           alignment=ft.MainAxisAlignment.CENTER,
                           vertical_alignment=ft.CrossAxisAlignment.CENTER),
        )
        card.opacity = 0.0
        card.scale = 0.94
        card.animate_opacity = ft.Animation(200, "easeOut")
        card.animate_scale = ft.Animation(220, "easeOut")
        modal_wrap.content = ft.Stack([barrier, holder], expand=True)
        modal_wrap.visible = True
        page.update()

        def _in():
            if _modal_card[0] is not card:
                return
            card.opacity = 1.0
            card.scale = 1.0
            try:
                page.update()
            except Exception:
                pass
        if ui_later(0.04, _in) is None:
            _in()

    def hide_card():
        card = _modal_card[0]
        if not card:
            return
        card.opacity = 0.0
        try:
            page.update()
        except Exception:
            pass

        def _final():
            if _modal_card[0] is not card:
                return
            modal_wrap.visible = False
            modal_wrap.content = ft.Container(expand=True)
            _modal_card[0] = None
            try:
                page.update()
            except Exception:
                pass
        if ui_later(0.14, _final) is None:
            _final()

    def notify(msg, kind="ok"):
        icon, color = {"ok": (CHECK_MARK, ACCENT),
                       "err": (CROSS_MARK, DANGER),
                       "warn": (WARN_MARK, AMBER)}[kind]
        pill = ft.Container(
            content=ft.Row(
                [
                    ft.Text(icon, size=14, weight=ft.FontWeight.W_700,
                            color=color),
                    ft.Text(msg, size=13, color=TEXT),
                ],
                spacing=10,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
            padding=ft.Padding.symmetric(horizontal=16, vertical=10),
            bgcolor=SURFACE_2,
            border_radius=12,
            border=ft.Border.all(1, color),
            opacity=0.0,
            offset=(0, 0.25),
            animate_opacity=ft.Animation(250, "easeOut"),
            animate_offset=ft.Animation(250, "easeOut"),
        )
        while len(toasts_column.controls) >= MAX_TOASTS:
            toasts_column.controls.pop(0)
        toasts_column.controls.append(pill)
        toast_wrapper.visible = True
        safe_update()
        dbg("toast show: %s" % msg)

        def show_in():
            pill.opacity = 1.0
            pill.offset = (0, 0)
            try:
                page.update()
            except Exception as ex:
                dbg("toast in ERR %r" % ex)

        ui_later(0.03, show_in)

        def hide():
            dbg("toast hide: %s" % msg)
            pill.opacity = 0.0
            pill.offset = (0, 0.25)
            try:
                page.update()
            except Exception as ex:
                dbg("toast fade ERR %r" % ex)

        ui_later(3.0, hide)

        def final():
            try:
                if pill in toasts_column.controls:
                    toasts_column.controls.remove(pill)
                if not toasts_column.controls:
                    toast_wrapper.visible = False
                page.update()
            except Exception as ex:
                dbg("toast final ERR %r" % ex)

        ui_later(3.25, final)

    status_dot = ft.Container(width=8, height=8, border_radius=4,
                              bgcolor=TEXT_DIM)
    status_text = ft.Text("Buscando L4D2...", size=12, color=TEXT_DIM,
                          max_lines=1, overflow=ft.TextOverflow.ELLIPSIS)
    counts_text = ft.Text("", size=12, color="#D3D8E3",
                          weight=ft.FontWeight.W_500)
    view_title = ft.Text("Mods en Versus", size=29,
                         weight=ft.FontWeight.W_800, color=TEXT)
    header_actions = ft.Container()
    pending_cleanup_text = ft.Text("", size=11, color=AMBER, expand=True)
    pending_cleanup_banner = ft.Container(
        content=ft.Row(
            [
                ft.Icon(ft.Icons.SCHEDULE, color=AMBER, size=17),
                pending_cleanup_text,
            ],
            spacing=8,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        ),
        bgcolor=AMBER_SOFT,
        border=ft.Border.all(1, AMBER),
        border_radius=8,
        padding=ft.Padding.symmetric(horizontal=12, vertical=9),
        visible=False,
    )

    def set_pending_cleanup(ids, announce=False):
        ids = set(ids)
        previous = set(state["_pending_cleanup_ids"])
        state["_pending_cleanup_ids"] = ids
        pending_cleanup_banner.visible = bool(ids)
        if ids:
            count = len(ids)
            pending_cleanup_text.value = (
                "%s desuscrito%s pendiente%s de limpiar. "
                "Se eliminará%s automáticamente al cerrar L4D2."
                % (_quant(count, "addon", "addons"),
                   "" if count == 1 else "s",
                   "" if count == 1 else "s",
                   "" if count == 1 else "n")
            )
            if announce and ids - previous:
                notify(pending_cleanup_text.value, "warn")
        try:
            sidebar_holder.content = build_sidebar()
        except Exception:
            pass
        safe_update()

    clear_box = ft.Container(
        content=ft.Icon(ft.Icons.CLOSE if hasattr(ft.Icons, "CLOSE")
                        else "\u2715", color=DANGER, size=16),
        padding=4,
        visible=False,
        ink=True,
        on_click=lambda e: clear_search(),
        tooltip="Limpiar búsqueda",
    )

    search_field = ft.TextField(
        hint_text="Buscar mods por título, ID o descripción...",
        border_color=BORDER, focused_border_color=ACCENT,
        color=TEXT, hint_style=ft.TextStyle(color=TEXT_DIM),
        bgcolor="#10131A",
        border_radius=12, height=46, content_padding=12,
        prefix_icon=ft.Icons.SEARCH,
        suffix_icon=clear_box,
    )

    def clear_search():
        state["_search_generation"] += 1
        pending = state.get("_search_task")
        if pending:
            pending.cancel()
        search_field.value = ""
        state["query"] = ""
        clear_box.visible = False
        refresh_list()

    list_view = ft.ListView(spacing=6, expand=True,
                            padding=ft.Padding.only(right=4))

    main_pane = make_pane(178, 244, page)
    workshop_button_ref = [None]
    folder_button_ref = [None]
    copy_id_button_ref = [None]
    detail_status_ref = [None]
    detail_fav_ref = [None]
    footer_left_text = ft.Text("Listo", size=12, color=ACCENT,
                               weight=ft.FontWeight.W_600)
    footer_selection_text = ft.Text("Sin selección", size=12, color=TEXT_DIM)

    preview_workers = {}
    preview_slots = asyncio.Semaphore(4)

    def load_preview(addon, pane):
        url = addon.get("_preview_url")
        if not url:
            return
        pane["generation"] = pane.get("generation", 0) + 1
        generation = pane["generation"]
        aid = addon["id"]
        load_generation = state["_load_generation"]

        async def _load():
            key = (aid, url)
            worker = preview_workers.get(key)
            if worker is None:
                async def download():
                    async with preview_slots:
                        return await asyncio.to_thread(core.get_cached_image, aid, url)

                worker = track_task(asyncio.create_task(download()))
                preview_workers[key] = worker

                def finished(done):
                    if preview_workers.get(key) is done:
                        preview_workers.pop(key, None)
                    if not done.cancelled():
                        done.exception()

                worker.add_done_callback(finished)
            try:
                path = await asyncio.shield(worker)
            except asyncio.CancelledError:
                return
            except Exception as ex:
                dbg("preview ERR %r" % ex)
                path = None
            if (not ui.request_is_current(
                    generation, pane.get("generation"), state["_closing"])
                    or load_generation != state["_load_generation"]
                    or pane["current_id"] != aid):
                return
            current = get_addon(aid)
            if current and current.get("_preview_url") == url:
                current["preview_local"] = path
            pane_set_img(pane, path)
            safe_update()

        try:
            track_task(page.run_task(_load))
        except Exception as ex:
            dbg("preview task ERR %r" % ex)

    def pane_set(pane, addon):
        pane["current_id"] = addon["id"]
        pane["title"].value = addon.get("title") or addon["id"]
        kind = ("PACK" if addon.get("is_pack") else
                ("VSCRIPT" if addon["is_vscript"] else "MOD"))
        pane["meta"].value = "%s  ·  %s  ·  %s" % (
            addon["id"], core.fmt_size(addon["size"]), kind)
        members = addon.get("pack_members") or []
        if members:
            pane["meta"].value += "  ·  %d mods incluidos" % len(members)
        if pane["desc"]:
            pane["desc"].value = (addon.get("description")
                                  or "Sin descripción disponible.")
        lp = addon.get("preview_local")
        dbg("pane_set %s local=%s url=%s" % (
            addon["id"], bool(lp and os.path.isfile(lp)), bool(addon.get("_preview_url"))))

        def _set_text(text):
            pane["img_layer"].blur = ft.Blur(0, 0)
            pane["img_layer"].opacity = 1.0
            pane["img_layer"].content = text

        def _show_image(path):
            pane_set_img(pane, path)

        if lp and os.path.isfile(lp):
            _show_image(lp)
        else:
            url = addon.get("_preview_url")
            if url:
                pane_set_img(pane, None, loading=True)
                _set_text(pane["img_layer"].content)
                load_preview(addon, pane)
            else:
                msg = ("Descargando datos de Steam..." if state.get("fetching")
                       else "Sin preview disponible")
                _set_text(ft.Text(msg, size=12, color=TEXT_DIM,
                                  text_align=ft.TextAlign.CENTER))

    def displayed_preview_id():
        hover_id = state.get("hover_preview_id")
        if hover_id and get_addon(hover_id):
            return hover_id
        return state.get("preview_id")

    def displayed_preview_addon():
        addon_id = displayed_preview_id()
        return get_addon(addon_id) if addon_id else None

    def preview_hover(addon):
        if not addon:
            return
        dbg("hover %s" % addon["id"])
        state["hover_preview_id"] = addon["id"]
        pane_set(main_pane, addon)
        update_detail_actions()
        safe_update()

    def preview_leave(addon):
        if not addon or state.get("hover_preview_id") != addon["id"]:
            return
        state["hover_preview_id"] = None
        selected = get_addon(state["preview_id"]) if state["preview_id"] else None
        if selected:
            pane_set(main_pane, selected)
        else:
            pane_clear(main_pane)
        update_detail_actions()
        safe_update()

    def make_hover(pane):
        def hov(addon):
            dbg("hover %s" % addon["id"])
            pane_set(pane, addon)
            safe_update()
        return hov

    def make_leave(pane):
        def leave(addon):
            if pane["current_id"] != addon["id"]:
                return
            pane_clear(pane)
            safe_update()
        return leave

    def show_preview(addon_id, force=False):
        dbg("show_preview %s force=%s" % (addon_id, force))
        if state["preview_id"] == addon_id and not force:
            return
        old = state["preview_id"]
        state["preview_id"] = addon_id
        state["hover_preview_id"] = None
        if old in state["rows"]:
            state["rows"][old].set_selected(False)
        if addon_id in state["rows"]:
            state["rows"][addon_id].set_selected(True)
        addon = next((a for a in state["addons"] if a["id"] == addon_id), None)
        if not addon:
            return
        pane_set(main_pane, addon)
        update_detail_actions()
        safe_update()

    def clear_preview(addon=None):
        if addon and state["preview_id"] != addon["id"]:
            return
        old = state["preview_id"]
        state["preview_id"] = None
        state["hover_preview_id"] = None
        if old in state["rows"]:
            state["rows"][old].set_selected(False)
        pane_clear(main_pane)
        update_detail_actions()
        safe_update()

    chip_controls = {}

    def chip_hover(e):
        on = str(getattr(e, "data", "")).lower() in ("true", "1")
        e.control.scale = 1.05 if on else 1.0
        e.control.update()

    CHIP_SEL_COLOR = {"Favoritos": AMBER}

    def build_chip(name):
        selected = name == state["category"]
        sel_color = CHIP_SEL_COLOR.get(name, ACCENT)
        chip = ft.Container(
            content=ft.Text(name, size=12,
                            color=BG if selected else TEXT_DIM,
                            weight=(ft.FontWeight.W_600 if selected
                                    else ft.FontWeight.NORMAL)),
            padding=ft.Padding.symmetric(horizontal=14, vertical=7),
            border_radius=20,
            bgcolor=sel_color if selected else SURFACE,
            border=None if selected else ft.Border.all(1, BORDER),
            on_click=lambda e, n=name: select_category(n),
            on_hover=chip_hover,
            animate_scale=ft.Animation(150, "easeOut"),
            ink=True,
        )
        chip_controls[name] = chip
        return chip

    chips_row = ft.Row([build_chip(c) for c in CATEGORIES], spacing=8,
                       scroll=ft.ScrollMode.AUTO, expand=True)

    def sort_toggled(e=None):
        state["sort_recent"] = not state["sort_recent"]
        sort_btn.text = ("Reciente primero" if state["sort_recent"]
                         else "Antiguo primero")
        refresh_list()

    sort_btn = ft.TextButton("Antiguo primero", on_click=sort_toggled,
                             icon=ft.Icons.SORT,
                             tooltip="Cambiar orden",
                             style=ft.ButtonStyle(color=TEXT,
                                                  text_style=ft.TextStyle(size=12),
                                                  padding=ft.Padding.symmetric(
                                                      horizontal=8, vertical=6)))

    def clear_selection(e=None):
        state["selected_ids"].clear()
        update_selection_controls()
        safe_update()
        notify("Selección desmarcada.", "ok")

    desmar_btn = ft.TextButton("Desmarcar selección",
                               on_click=clear_selection,
                               visible=False,
                               style=ft.ButtonStyle(color=ACCENT,
                                                    text_style=ft.TextStyle(size=12),
                                                    padding=ft.Padding.symmetric(
                                                        horizontal=8, vertical=6)))

    def select_category(name):
        dbg("category %s" % name)
        state["category"] = name
        for n, c in chip_controls.items():
            sel = n == name
            sel_color = CHIP_SEL_COLOR.get(n, ACCENT)
            c.bgcolor = sel_color if sel else SURFACE
            c.border = None if sel else ft.Border.all(1, BORDER)
            c.content.color = BG if sel else TEXT_DIM
            c.content.weight = (ft.FontWeight.W_600 if sel
                                else ft.FontWeight.NORMAL)
        refresh_list()

    def do_play(e):
        try:
            open_target("steam://rungameid/550")
            notify("Lanzando Left 4 Dead 2 mediante Steam...", "ok")
        except Exception:
            notify("No se pudo lanzar Steam.", "err")

    def launch_external(url):
        async def _open():
            try:
                await page.launch_url(url)
            except Exception:
                notify("No se pudo abrir el navegador.", "err")
        try:
            page.run_task(_open)
        except Exception:
            try:
                open_target(url)
            except Exception:
                notify("No se pudo abrir el navegador.", "err")

    def open_tiktok(e):
        launch_external(TIKTOK_URL)

    def open_steam(e):
        a = displayed_preview_addon()
        if not a:
            notify("Pase el cursor sobre un addon primero.", "warn")
            return
        launch_external("https://steamcommunity.com/sharedfiles/"
                        "filedetails/?id=%s" % a["id"])

    def open_folder(e):
        a = displayed_preview_addon()
        if not a:
            notify("Pase el cursor sobre un addon primero.", "warn")
            return
        try:
            open_target(os.path.dirname(a["path"]))
        except Exception:
            notify("No se pudo abrir la carpeta.", "err")

    async def copy_addon_id(e):
        a = displayed_preview_addon()
        if not a:
            notify("Pase el cursor sobre un addon primero.", "warn")
            return
        if await copy_text_to_clipboard(page, a["id"], log=dbg):
            notify("ID copiado al portapapeles.", "ok")
        else:
            notify("No se pudo copiar el ID.", "err")

    def update_detail_actions():
        addon = displayed_preview_addon()
        if workshop_button_ref[0]:
            workshop_button_ref[0].disabled = not bool(
                addon and addon["id"].isdigit())
        if folder_button_ref[0]:
            folder_button_ref[0].disabled = not bool(
                addon and os.path.isdir(os.path.dirname(addon["path"])))
        if copy_id_button_ref[0]:
            copy_id_button_ref[0].disabled = not bool(addon)
        if detail_status_ref[0]:
            is_active = bool(addon and addon["id"] in state["active_ids"])
            detail_status_ref[0].content.controls[1].value = (
                "Activo" if is_active else "Inactivo")
            detail_status_ref[0].content.controls[0].color = (
                ACCENT if is_active else TEXT_DIM)
            detail_status_ref[0].bgcolor = ACCENT_SOFT if is_active else SURFACE_2
            detail_status_ref[0].border = ft.Border.all(
                1, ACCENT if is_active else BORDER)
        if detail_fav_ref[0]:
            is_fav = bool(addon and addon["id"] in state["favs"])
            detail_fav_ref[0].content.value = "★" if is_fav else "☆"
            detail_fav_ref[0].content.color = AMBER if is_fav else TEXT_DIM

    def collect_health_snapshot(refresh_running=False):
        return diagnostics.collect_health_snapshot(
            state, _cfg_path, refresh_running=refresh_running, log=dbg)

    async def refresh_health_async(refresh_running=False):
        try:
            snapshot = await asyncio.to_thread(
                collect_health_snapshot, refresh_running)
        except Exception as ex:
            dbg("health snapshot ERR %r" % ex)
            return
        if not state["_closing"]:
            state["_health_snapshot"] = snapshot

    def do_restore_last_config(e=None):
        if not state["l4d2"]:
            notify("No se encontró L4D2.", "warn")
            return
        if state["_l4d2_was_running"] is True:
            notify("Cierre L4D2 antes de restaurar la configuración.", "warn")
            return
        config = state.get("last_config") or {}
        ids = [str(value) for value in config.get("ids", [])]
        if not ids:
            notify("No hay una última configuración guardada todavía.", "warn")
            return

        installed = {addon["id"] for addon in state["addons"]}
        summary = ui.last_config_summary(config, installed, state["active_ids"])
        missing = [addon_id for addon_id in ids if addon_id not in installed]
        target = [addon_id for addon_id in ids if addon_id in installed]
        current = set(state["active_ids"])
        to_disable = sorted(current - set(target))
        to_enable = [get_addon(addon_id) for addon_id in target
                     if addon_id not in current and get_addon(addon_id)]

        def confirm_last():
            if state.get("_restore_last_busy"):
                return
            state["_restore_last_busy"] = True
            l4d2 = state["l4d2"]
            close_dlg(dlg)
            progress = show_progress("Aplicando última configuración...",
                                     "Actualizando los addons activos de L4D2.")

            async def _run_last():
                error = None
                actual = None
                try:
                    if await asyncio.to_thread(core.l4d2_running):
                        raise RuntimeError("Cierre L4D2 antes de aplicar la configuración.")
                    current_ids = set(await asyncio.to_thread(core.currently_enabled, l4d2))
                    disable_ids = sorted(current_ids - set(target))
                    compat = [dict(get_addon(aid)) for aid in target
                              if aid not in current_ids and get_addon(aid)
                              and not get_addon(aid).get("is_vscript")]
                    if disable_ids or compat:
                        await save_last_config_async(
                            "Antes de volver a la última configuración", l4d2)
                    if disable_ids and not await asyncio.to_thread(
                            core.disable, l4d2, disable_ids, debug_log):
                        raise RuntimeError("No se pudieron quitar todos los addons anteriores.")
                    if compat and not await asyncio.to_thread(
                            core.enable, l4d2, compat, debug_log):
                        raise RuntimeError("No se pudieron activar todos los addons guardados.")
                except Exception as ex:
                    error = str(ex)
                    dbg("restore last ERR %r" % ex)
                finally:
                    try:
                        actual = set(await asyncio.to_thread(core.currently_enabled, l4d2))
                    except Exception as ex:
                        error = error or str(ex)
                    state["_restore_last_busy"] = False
                    close_progress(progress)
                if state["_closing"] or state["l4d2"] != l4d2:
                    return
                if actual is not None:
                    state["active_ids"] = actual
                complete = actual == set(ids) and not error
                if complete:
                    state["selected_ids"].clear()
                refresh_list()
                if complete:
                    notify("Última configuración aplicada (%s)." % _quant(
                        len(actual), "addon", "addons"), "ok")
                else:
                    msg = ("No se pudo verificar la configuración activa." if actual is None
                           else "Configuración parcial: %d de %d addons guardados activos." % (
                               len(actual & set(ids)), len(ids)))
                    if missing:
                        msg += " %d no instalado(s)." % len(missing)
                    extra = (actual or set()) - set(ids)
                    if extra:
                        msg += " %d anterior(es) aún activo(s)." % len(extra)
                    if error:
                        msg += " " + error
                    notify(msg, "warn" if actual is not None else "err")

            try:
                track_task(page.run_task(_run_last))
            except Exception as ex:
                state["_restore_last_busy"] = False
                close_progress(progress)
                dbg("restore last task ERR %r" % ex)
                notify("No se pudo iniciar la restauración de configuración.", "err")

        items = [
            "Se intentará volver a %s." % _quant(
                summary["count"], "addon guardado", "addons guardados"),
            "Se activarán %d y se quitarán %d según el estado actual." % (
                len(to_enable), len(to_disable)),
            "Guardada: %s" % (summary["saved_at"] or "sin fecha registrada"),
        ]
        if missing:
            items.append("%d addon(s) ya no están instalados y se omitirán." %
                         len(missing))
        cnt = confirm_dialog_content(
            ft.Icons.RESTORE,
            "Volver a última configuración",
            "Restaura la combinación activa anterior guardada automáticamente.",
            items,
            note=("No se borran VPKs de Workshop. Solo se ajustan entradas "
                  "gestionadas por el loader."),
            width=500,
            color=ACCENT,
        )
        dlg = ft.AlertDialog(
            content=cnt,
            actions=[
                ft.TextButton("Cancelar",
                              on_click=lambda ev: close_dialog_anim(cnt)),
                ft.FilledButton(
                    "Aplicar última config",
                    icon=ft.Icons.RESTORE,
                    on_click=lambda ev: confirm_last(),
                    style=ft.ButtonStyle(
                        bgcolor=ACCENT, color=BG,
                        shape=ft.RoundedRectangleBorder(radius=8))),
            ],
            modal=True,
        )
        show_dlg(dlg)
        animate_display(cnt)

    async def open_diagnostic(e=None):
        generation = state['_load_generation']
        snap = await asyncio.to_thread(
            diagnostics.collect_health_snapshot, dict(state), _cfg_path, True, dbg)
        if state['_closing'] or state['_load_generation'] != generation:
            return
        state['_l4d2_was_running'] = snap['game_running']
        state['_game_status_error'] = snap['game_status_error']
        report = ui.format_diagnostic_report(snap)
        warnings = ui.diagnostic_warnings(snap)

        async def copy_report(ev=None):
            if await copy_text_to_clipboard(page, report, log=dbg):
                notify("Diagnóstico copiado al portapapeles.", "ok")
            else:
                notify("No se pudo copiar el diagnóstico.", "err")

        def metric_card(icon, label, value, color=TEXT):
            return ft.Container(
                content=ft.Row(
                    [
                        ft.Container(
                            content=ft.Icon(icon, size=24, color=ACCENT),
                            width=54,
                            height=54,
                            border_radius=12,
                            bgcolor=ACCENT_SOFT,
                            border=ft.Border.all(1, "#1E8B55"),
                            alignment=ft.Alignment.CENTER,
                        ),
                        ft.Column(
                            [
                                ft.Text(label, size=13, color=TEXT_DIM,
                                        max_lines=1,
                                        overflow=ft.TextOverflow.ELLIPSIS),
                                ft.Text(value, size=24, color=color,
                                        weight=ft.FontWeight.W_800,
                                        max_lines=1,
                                        overflow=ft.TextOverflow.ELLIPSIS),
                            ],
                            spacing=4,
                            expand=True,
                        ),
                    ],
                    spacing=14,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
                expand=True,
                height=86,
                bgcolor="#111821",
                border=ft.Border.all(1, "#263747"),
                border_radius=10,
                padding=14,
            )

        def detail_row(icon, label, value, ok=True):
            color = ACCENT if ok else AMBER
            return ft.Row(
                [
                    ft.Container(width=7, height=7,
                                 border_radius=4, bgcolor=color),
                    ft.Icon(icon, size=17, color=TEXT_DIM),
                    ft.Text(label, size=13, color=TEXT_DIM, expand=True,
                            max_lines=1, overflow=ft.TextOverflow.ELLIPSIS),
                    ft.Text(value, size=13, color=TEXT,
                            weight=ft.FontWeight.W_700,
                            max_lines=1, overflow=ft.TextOverflow.ELLIPSIS),
                ],
                spacing=10,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            )

        alert_color = AMBER if warnings else ACCENT
        alert_title = ("Requiere atención" if warnings
                       else "Todo se ve correcto")
        alert_items = warnings[:3] if warnings else [
            "No se detectaron alertas principales."
        ]
        if len(warnings) > 3:
            alert_items.append("+ %d alerta(s) más en el reporte." %
                               (len(warnings) - 3))
        alert_icon = getattr(
            ft.Icons, "WARNING_AMBER_ROUNDED",
            getattr(ft.Icons, "WARNING", ft.Icons.INFO_OUTLINE))
        ok_icon = ft.Icons.CHECK_CIRCLE_OUTLINE if not warnings else alert_icon
        cnt = dialog_shell(
            ft.Column(
                [
                    ft.Row(
                        [
                            ft.Container(
                                content=ft.Row(
                                    [
                                        ft.Container(
                                            content=ft.Icon(
                                                getattr(
                                                    ft.Icons,
                                                    "FACT_CHECK_OUTLINED",
                                                    ft.Icons.INFO_OUTLINE),
                                                size=30,
                                                color=ACCENT),
                                            width=62,
                                            height=62,
                                            border_radius=14,
                                            bgcolor=ACCENT_SOFT,
                                            border=ft.Border.all(1, ACCENT),
                                            alignment=ft.Alignment.CENTER,
                                        ),
                                        ft.Column(
                                            [
                                                ft.Text("Diagnóstico", size=24,
                                                        color=TEXT,
                                                        weight=ft.FontWeight.W_800),
                                                ft.Text(
                                                    "Resumen listo para soporte o Discord.",
                                                    size=14,
                                                    color=TEXT_DIM),
                                            ],
                                            spacing=3,
                                            expand=True,
                                        ),
                                    ],
                                    spacing=16,
                                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                                ),
                                expand=True,
                            ),
                            ft.IconButton(
                                icon=ft.Icons.CLOSE,
                                icon_color=TEXT_DIM,
                                tooltip="Cerrar",
                                on_click=lambda ev: close_dialog_anim(cnt),
                                style=ft.ButtonStyle(
                                    bgcolor=SURFACE,
                                    shape=ft.RoundedRectangleBorder(radius=10)),
                            ),
                        ],
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    ft.Row(
                        [
                            metric_card(
                                getattr(ft.Icons, "INVENTORY_2_OUTLINED",
                                        ft.Icons.VIEW_MODULE),
                                "Addons instalados",
                                str(snap["addon_count"]),
                                TEXT),
                            metric_card(ft.Icons.PLAY_ARROW_OUTLINED,
                                        "Activos",
                                        str(snap["active_count"]),
                                        ACCENT),
                            metric_card(
                                getattr(ft.Icons, "MONITOR_HEART_OUTLINED",
                                        ft.Icons.INFO_OUTLINE),
                                "Estado",
                                "Revisar" if warnings else "Correcto",
                                alert_color),
                        ],
                        spacing=14,
                    ),
                    ft.Container(
                        content=ft.Row(
                            [
                                ft.Container(
                                    content=ft.Icon(ok_icon, size=42,
                                                    color=alert_color),
                                    width=70,
                                    height=70,
                                    border_radius=36,
                                    bgcolor=(AMBER_SOFT if warnings
                                             else ACCENT_SOFT),
                                    border=ft.Border.all(1, alert_color),
                                    alignment=ft.Alignment.CENTER,
                                ),
                                ft.Column(
                                    [
                                        ft.Text(alert_title, size=13,
                                                color=TEXT,
                                                weight=ft.FontWeight.W_800),
                                        *[
                                            ft.Text(item, size=11,
                                                    color=alert_color,
                                                    max_lines=1,
                                                    overflow=ft.TextOverflow.ELLIPSIS)
                                            for item in alert_items
                                        ],
                                    ],
                                    spacing=3,
                                    expand=True,
                                ),
                            ],
                            spacing=10,
                            vertical_alignment=ft.CrossAxisAlignment.START,
                        ),
                        bgcolor=AMBER_SOFT if warnings else ACCENT_SOFT,
                        border=ft.Border.all(1, alert_color),
                        border_radius=10,
                        padding=18,
                    ),
                    ft.Container(
                        content=ft.Row(
                            [
                                ft.Column(
                                    [
                                        detail_row(
                                                   getattr(ft.Icons,
                                                           "SPORTS_ESPORTS",
                                                           ft.Icons.INFO_OUTLINE),
                                                   "Juego",
                                                   "Desconocido" if snap["game_running"] is None
                                                   else "Abierto" if snap["game_running"]
                                                   else "Cerrado",
                                                   snap["game_running"] is False),
                                        detail_row(
                                                   getattr(ft.Icons, "STEAM",
                                                           ft.Icons.LINK),
                                                   "Workshop",
                                                   "Detectado" if snap["workshop_exists"]
                                                   else "No detectado",
                                                   snap["workshop_exists"]),
                                        detail_row(
                                                   ft.Icons.DESCRIPTION_OUTLINED,
                                                   "gameinfo.txt",
                                                   "Escribible" if snap["gameinfo_writable"]
                                                   else "Bloqueado",
                                                   snap["gameinfo_writable"]),
                                    ],
                                    spacing=12,
                                    expand=True,
                                ),
                                ft.Container(width=1, height=112,
                                             bgcolor="#263747"),
                                ft.Column(
                                    [
                                        detail_row(
                                                   getattr(ft.Icons,
                                                           "CLEANING_SERVICES",
                                                           ft.Icons.DELETE_OUTLINE),
                                                   "Limpieza",
                                                   str(snap["pending_cleanup_count"]),
                                                   not snap["pending_cleanup_count"]),
                                        detail_row(
                                                   ft.Icons.VISIBILITY_OUTLINED,
                                                   "Visión infectado",
                                                   snap["vision_state"],
                                                   snap["vision_state"] != "off"),
                                        detail_row(
                                                   ft.Icons.LIST_ALT,
                                                   "Seleccionados",
                                                   str(snap["selected_count"]),
                                                   True),
                                    ],
                                    spacing=12,
                                    expand=True,
                                ),
                            ],
                            spacing=22,
                        ),
                        bgcolor="#111821",
                        border=ft.Border.all(1, "#263747"),
                        border_radius=10,
                        padding=16,
                    ),
                    ft.Container(
                        content=ft.Column(
                            [
                                ft.Row(
                                    [
                                        ft.Icon(ft.Icons.DESCRIPTION_OUTLINED,
                                                size=18, color=TEXT_DIM),
                                        ft.Text("Reporte técnico", size=16,
                                                color=TEXT,
                                                weight=ft.FontWeight.W_800),
                                        ft.Container(expand=True),
                                        ft.Icon(getattr(ft.Icons, "CONTENT_COPY",
                                                        ft.Icons.COPY),
                                                size=16, color=TEXT_DIM),
                                        ft.Text("Copiable", size=12,
                                                color=TEXT_DIM),
                                    ],
                                    spacing=8,
                                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                                ),
                                ft.TextField(
                                    value=report,
                                    multiline=True,
                                    read_only=True,
                                    min_lines=8,
                                    max_lines=8,
                                    width=696,
                                    border_color="#263747",
                                    focused_border_color=ACCENT,
                                    color=TEXT,
                                    text_size=12,
                                    text_style=ft.TextStyle(
                                        font_family="Consolas"),
                                    bgcolor="#0C0F16",
                                    border_radius=8,
                                    content_padding=14,
                                ),
                            ],
                            spacing=12,
                        ),
                        bgcolor="#111821",
                        border=ft.Border.all(1, "#263747"),
                        border_radius=10,
                        padding=10,
                    ),
                    ft.Divider(color="#263747", height=1),
                    ft.Row(
                        [
                            ft.Container(expand=True),
                            ft.TextButton(
                                "Cerrar",
                                on_click=lambda ev: close_dialog_anim(cnt),
                                style=ft.ButtonStyle(
                                    color=TEXT,
                                    bgcolor="#1A2633",
                                    padding=ft.Padding.symmetric(
                                        horizontal=28, vertical=14),
                                    shape=ft.RoundedRectangleBorder(radius=10),
                                ),
                            ),
                            ft.FilledButton(
                                "Copiar reporte",
                                icon=getattr(ft.Icons, "CONTENT_COPY",
                                             ft.Icons.COPY),
                                on_click=copy_report,
                                style=ft.ButtonStyle(
                                    bgcolor=ACCENT, color=BG,
                                    padding=ft.Padding.symmetric(
                                        horizontal=28, vertical=14),
                                    shape=ft.RoundedRectangleBorder(radius=10),
                                ),
                            ),
                        ],
                        spacing=12,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                ],
                spacing=14,
                tight=True,
            ),
            760,
            padded=True,
        )
        dlg = ft.AlertDialog(
            content=cnt,
            modal=True,
            actions=[],
            bgcolor=SURFACE_2,
            content_padding=0,
            actions_padding=0,
            shape=ft.RoundedRectangleBorder(radius=18),
        )
        show_dlg(dlg)
        animate_display(cnt)

    def update_dialog_content(release, asset, status_text, progress_bar,
                              width=470):
        version = str((release or {}).get("tag_name") or "").lstrip("v")
        notes = l4d2_updater.release_notes(release)
        size = l4d2_updater.format_size((asset or {}).get("size"))
        return dialog_shell(
            ft.Column(
                [
                    modal_header(
                        getattr(ft.Icons, "SYSTEM_UPDATE_ALT",
                                ft.Icons.UPDATE),
                        "Actualizacion disponible",
                        "Version %s (tienes %s)" % (version, APP_VERSION),
                        ACCENT),
                    ft.Container(
                        content=ft.Column(
                            [
                                ft.Row(
                                    [
                                        ft.Text("Notas de la release",
                                                size=12, color=TEXT_DIM,
                                                weight=ft.FontWeight.W_600),
                                        ft.Container(expand=True),
                                        ft.Text(size, size=11, color=TEXT_DIM),
                                    ],
                                    spacing=8),
                                ft.Text(notes, size=12, color=TEXT_DIM,
                                        max_lines=8,
                                        overflow=ft.TextOverflow.ELLIPSIS),
                            ],
                            spacing=8,
                        ),
                        bgcolor=SURFACE,
                        border=ft.Border.all(1, BORDER),
                        border_radius=8,
                        padding=12,
                    ),
                    ft.Container(
                        content=ft.Column(
                            [
                                progress_bar,
                                status_text,
                            ],
                            spacing=8,
                        ),
                        bgcolor=SURFACE,
                        border=ft.Border.all(1, BORDER),
                        border_radius=8,
                        padding=12,
                    ),
                ],
                spacing=12,
                tight=True,
            ),
            width,
        )

    async def check_update(e=None, silent=False):
        if state.get("_update_pending_restart"):
            if not silent:
                notify("Reinicia el loader para usar la actualizacion instalada.", "ok")
            return
        if state.get("_update_busy"):
            return
        state["_update_busy"] = True
        try:
            release = await asyncio.to_thread(l4d2_updater.fetch_latest_release)
        except Exception as ex:
            dbg("update check ERR %r" % ex)
            release = None
        finally:
            state["_update_busy"] = False
        if state["_closing"]:
            return
        if not release or not release.get("tag_name"):
            if not silent:
                notify("No se pudo consultar GitHub.", "err")
            return
        version = str(release["tag_name"]).lstrip("v")
        if not l4d2_updater.is_newer(APP_VERSION, version):
            state["update_info"] = None
            await refresh_health_async()
            sidebar_holder.content = build_sidebar()
            safe_update()
            if not silent:
                notify("Ya tienes la ultima version (%s)." % APP_VERSION,
                       "ok")
            return
        state["update_info"] = {"version": version, "release": release}
        await refresh_health_async()
        sidebar_holder.content = build_sidebar()
        safe_update()
        if not silent:
            open_update_dialog(release)
        else:
            notify("Hay una nueva version: %s" % version, "warn")

    def open_update_dialog(release):
        asset = l4d2_updater.find_asset(release)
        if not asset:
            notify("La release no tiene un archivo para Linux.", "warn")
            launch_external(release.get("html_url") or
                            "https://github.com/%s/releases" %
                            l4d2_updater.REPO_SLUG)
            return
        progress_bar = ft.ProgressBar(width=422, color=ACCENT,
                                       bgcolor=BORDER, value=0)
        status_text = ft.Text("Listo para descargar.", size=12,
                              color=TEXT_DIM)
        content = update_dialog_content(release, asset, status_text,
                                        progress_bar)
        dlg = ft.AlertDialog(
            content=content,
            modal=True,
            actions=[],
            bgcolor=SURFACE_2,
            content_padding=0,
            actions_padding=0,
            shape=ft.RoundedRectangleBorder(radius=18),
        )

        async def download_and_apply(ev=None):
            if l4d2_updater.is_frozen():
                notify("Esta build no se actualiza en sitio: descarga la "
                       "nueva version desde GitHub.", "warn")
                launch_external(release.get("html_url") or
                                "https://github.com/%s/releases" %
                                l4d2_updater.REPO_SLUG)
                return
            if state.get("_update_busy"):
                return
            state["_update_busy"] = True
            download_button.disabled = True
            safe_update()
            try:
                with tempfile.TemporaryDirectory(prefix="l4d2-loader-update-") as folder:
                    destination = os.path.join(folder, "update.zip")
                    progress = {"done": 0, "total": int(asset.get("size") or 0)}

                    def on_progress(done, total):
                        progress.update(done=done, total=total or progress["total"])

                    task = asyncio.create_task(asyncio.to_thread(
                        l4d2_updater.download_asset, asset, destination, on_progress))
                    while not task.done():
                        if not state["_closing"]:
                            done, total = progress["done"], progress["total"]
                            try:
                                progress_bar.value = min(1, done / total) if total else None
                                status_text.value = "Descargando... %s de %s" % (
                                    l4d2_updater.format_size(done), l4d2_updater.format_size(total))
                                progress_bar.update()
                                status_text.update()
                            except Exception:
                                pass
                        await asyncio.sleep(0.2)
                    await task
                    if state["_closing"]:
                        return
                    status_text.value = "Verificando e instalando actualizacion..."
                    progress_bar.value = None
                    safe_update()
                    result = await asyncio.to_thread(l4d2_updater.apply_update, destination,
                                                     l4d2_updater.app_root())
                if state["_closing"]:
                    return
                download_button.visible = False
                restart_button.visible = True
                progress_bar.value = 1
                status_text.value = "Actualizacion aplicada (%d archivos)." % result.get("files", 0)
                status_text.color = ACCENT
                state["update_info"] = None
                state["_update_pending_restart"] = True
                await refresh_health_async()
                sidebar_holder.content = build_sidebar()
                safe_update()
                notify("Actualizacion aplicada. Reinicia el loader.", "ok")
            except Exception as ex:
                if not state["_closing"]:
                    status_text.value = str(ex)
                    status_text.color = DANGER
                    notify(str(ex), "err")
            finally:
                state["_update_busy"] = False
                download_button.disabled = False
                if not state["_closing"]:
                    safe_update()

        download_button = ft.FilledButton(
            "Actualizar ahora",
            icon=getattr(ft.Icons, "DOWNLOAD", ft.Icons.SAVE_ALT),
            on_click=download_and_apply,
            style=ft.ButtonStyle(bgcolor=ACCENT, color=BG,
                                 shape=ft.RoundedRectangleBorder(radius=8)),
        )
        restart_button = ft.FilledButton(
            "Reiniciar", visible=False,
            icon=getattr(ft.Icons, "RESTART_ALT", ft.Icons.REFRESH),
            on_click=lambda ev: restart_app(),
            style=ft.ButtonStyle(bgcolor=AMBER, color=BG,
                                 shape=ft.RoundedRectangleBorder(radius=8)),
        )
        actions = ft.Row(
            [
                ft.TextButton("Ver en GitHub",
                              on_click=lambda ev: launch_external(
                                  release.get("html_url") or
                                  "https://github.com/%s/releases" %
                                  l4d2_updater.REPO_SLUG)),
                ft.Container(expand=True),
                ft.TextButton("Cerrar", on_click=lambda ev: close_dlg(dlg)),
                download_button, restart_button,
            ],
            spacing=8,
        )
        content.content.controls.append(actions)
        show_dlg(dlg)
        animate_display(content)

    def restart_app():
        if not l4d2_updater.restart(l4d2_updater.app_root()):
            notify("No se pudo reiniciar el loader.", "err")
            return
        notify("Reiniciando...", "ok")

        def _quit():
            try:
                page.run_task(close_window)
            except Exception:
                shutdown()

        ui_later(0.6, _quit)

    async def toggle_vision(e):
        if not state["l4d2"]:
            notify("No se encontró L4D2.", "warn")
            return
        if not await require_game_closed():
            return
        if state.get("_vision_busy"):
            return
        state["_vision_busy"] = True
        l4d2 = state["l4d2"]

        async def _run_vision():
            try:
                st = await asyncio.to_thread(core.vision_state, l4d2)
                if st == "unknown":
                    notify("No hay archivos de visión de infectado en el juego.", "warn")
                    return
                operation = core.restore_infected_vision if st == "off" else core.disable_infected_vision
                ok = await asyncio.to_thread(operation, l4d2, log=debug_log)
                if state["_closing"]:
                    return
                if ok:
                    notify("Visión de infectado restaurada (tinte normal)." if st == "off"
                           else "Visión de infectado quitada (sin tinte naranja/azul).", "ok")
                else:
                    notify("No se pudo cambiar la visión de infectado.", "err")
                sidebar_holder.content = build_sidebar()
                safe_update()
            except Exception as ex:
                dbg("vision ERR %r" % ex)
                if not state["_closing"]:
                    notify("No se pudo cambiar la visión de infectado: %s" % ex, "err")
            finally:
                state["_vision_busy"] = False

        try:
            track_task(page.run_task(_run_vision))
        except Exception as ex:
            state["_vision_busy"] = False
            notify("No se pudo iniciar el cambio de visión: %s" % ex, "err")

    async def restore_original_clicked(e):
        await do_restore(e)

    def build_sidebar():
        snapshot = state.get("_health_snapshot")
        if snapshot is None:
            snapshot = collect_health_snapshot()
            state["_health_snapshot"] = snapshot
        return l4d2_sidebar.build_sidebar(
            state=state,
            health_snapshot=snapshot,
            icon_path=ICONO,
            on_play=do_play,
            on_nav=lambda view: switch_view(view),
            on_diagnostic=open_diagnostic,
            on_restore_last=do_restore_last_config,
            on_restore_original=restore_original_clicked,
            on_toggle_vision=toggle_vision,
            on_tiktok=open_tiktok,
            tiktok_url=TIKTOK_URL,
            on_check_update=check_update,
            on_sprays=lambda e: track_task(page.run_task(open_spray_dialog, e)),
            on_tools=lambda e: track_task(page.run_task(open_tools_dialog, e)),
            on_menu=lambda e: track_task(page.run_task(open_menu_dialog, e)),
        )

    sidebar_holder = ft.Container(content=build_sidebar(), padding=18,
                                  bgcolor="#10131A")

    def switch_view(v):
        if state["view"] == v:
            return
        dbg("switch_view %s" % v)
        state["view"] = v
        state["_render_signature"] = None
        state["preview_id"] = None
        sidebar_holder.content = build_sidebar()
        titles = {
            "mods": "Mods en Versus",
            "activos": "Addons activos",
        }
        view_title.value = titles.get(v, "Mods en Versus")
        header_actions.content = build_header_actions()
        refresh_list()

    enable_button_ref = [None]
    remove_button_ref = [None]
    remove_all_button_ref = [None]

    def choose_l4d2_path(e=None):
        async def _pick():
            initial = state.get("manual_l4d2_path") or state.get("l4d2") or ""
            title = ("Selecciona Left 4 Dead 2, left4dead2, "
                     "addons, workshop o una Steam Library")
            selected = None
            try:
                result = folder_picker.get_directory_path(
                    dialog_title=title,
                    initial_directory=initial if os.path.isdir(initial) else None,
                )
                selected = await result if hasattr(result, "__await__") else result
            except Exception as ex:
                dbg("folder picker ERR %r" % ex)
                selected = await asyncio.to_thread(
                    pick_directory_native, title,
                    initial if os.path.isdir(initial) else None)
                if selected is None:
                    notify("No se pudo abrir el selector de carpeta.", "err")
                    return
            if not selected:
                return
            resolved = core.resolve_l4d2_path(selected)
            if not resolved:
                notify("Esa carpeta no parece contener Left 4 Dead 2.", "err")
                return
            if not save_config_file("game_path.json", {"path": resolved}):
                notify("No se pudo guardar la ruta de L4D2.", "err")
                return
            state["manual_l4d2_path"] = resolved
            notify("Ruta de L4D2 guardada. Recargando mods...", "ok")
            load_addons()

        try:
            track_task(page.run_task(_pick))
        except Exception as ex:
            dbg("folder picker task ERR %r" % ex)
            notify("No se pudo abrir el selector de carpeta.", "err")

    def build_header_actions():
        style = ft.ButtonStyle(bgcolor=ACCENT, color=BG,
                               text_style=ft.TextStyle(size=13),
                               padding=ft.Padding.symmetric(horizontal=14,
                                                             vertical=10),
                               shape=ft.RoundedRectangleBorder(radius=8))
        style.bgcolor = {
            ft.ControlState.DEFAULT: ACCENT,
            ft.ControlState.DISABLED: BORDER,
        }
        style.color = {
            ft.ControlState.DEFAULT: BG,
            ft.ControlState.DISABLED: TEXT_DIM,
        }
        if state["view"] == "activos":
            remove_button_ref[0] = ft.FilledButton(
                "Quitar addon", on_click=do_quitar_addon,
                disabled=not state["active_ids"],
                style=ft.ButtonStyle(
                    bgcolor=SURFACE_2, color=TEXT,
                    shape=ft.RoundedRectangleBorder(radius=8)))
            remove_all_button_ref[0] = ft.TextButton(
                "Quitar todos", on_click=do_quitar_todos,
                disabled=not state["active_ids"],
                style=ft.ButtonStyle(color=DANGER))
            return ft.Row(
                [
                    remove_button_ref[0],
                    remove_all_button_ref[0],
                ],
                spacing=8,
            )
        enable_button_ref[0] = ft.FilledButton(
            "Habilitar",
            icon=ft.Icons.CHECK_CIRCLE_OUTLINE,
            on_click=do_enable,
            disabled=not state["selected_ids"],
            tooltip="Habilitar addons seleccionados",
            style=style,
        )
        return ft.Row(
            [
                ft.Container(
                    content=ft.TextButton(
                        "Buscar ruta",
                        icon=(ft.Icons.FOLDER_OPEN if hasattr(
                            ft.Icons, "FOLDER_OPEN") else ft.Icons.FOLDER),
                        on_click=choose_l4d2_path,
                        style=ft.ButtonStyle(
                            color=TEXT,
                            text_style=ft.TextStyle(size=12),
                            padding=ft.Padding.symmetric(
                                horizontal=10, vertical=6),
                        ),
                    ),
                    bgcolor=SURFACE_2,
                    border_radius=8,
                    border=ft.Border.all(1, BORDER),
                    ink=True,
                ),
                ft.Container(
                    content=ft.TextButton("Presets", on_click=open_presets,
                                          style=ft.ButtonStyle(
                                              color=ACCENT,
                                              text_style=ft.TextStyle(size=12),
                                              padding=ft.Padding.symmetric(
                                                  horizontal=10, vertical=6))),
                    bgcolor=SURFACE_2,
                    border_radius=8,
                    border=ft.Border.all(1, BORDER),
                    ink=True,
                ),
                enable_button_ref[0],
            ],
            spacing=6,
        )

    def load_addons():
        state["_load_generation"] += 1
        generation = state["_load_generation"]
        state["fetching"] = True
        if state.get("_load_progress"):
            close_progress(state["_load_progress"])
        load_progress = show_progress(
            "Cargando mods...",
            "Escaneando addons instalados y datos del Workshop.",
        )
        state["_load_progress"] = load_progress

        def finish_load_progress():
            progress = load_progress
            if state.get("_load_progress") is progress:
                state["_load_progress"] = None
            close_progress(progress)

        async def _scan():
            l4d2 = await asyncio.to_thread(
                core.find_l4d2, state.get("manual_l4d2_path"))
            if not ui.request_is_current(
                    generation, state["_load_generation"], state["_closing"]):
                finish_load_progress()
                return
            state["l4d2"] = l4d2
            if not l4d2:
                state["fetching"] = False
                finish_load_progress()
                status_dot.bgcolor = DANGER
                status_text.value = "L4D2 no encontrado"
                counts_text.value = ""
                safe_update()
                notify("No se encontró L4D2. Verifique que Steam esté instalado.",
                       "err")
                return

            await retire_legacy_glows(l4d2)
            status_dot.bgcolor = ACCENT
            status_text.value = os.path.basename(l4d2)
            status_text.tooltip = l4d2
            gi = os.path.join(l4d2, "left4dead2", "gameinfo.txt")
            if os.path.isfile(gi) and not os.access(gi, os.W_OK):
                notify("El archivo gameinfo.txt no es escribible; ejecute la "
                       "app como administrador.", "warn")

            pending_legacy = await asyncio.to_thread(core.migrate_legacy_addons, l4d2, debug_log)
            if pending_legacy:
                notify('Hay addons antiguos sin origen verificable; se conservaron sus archivos.', 'warn')
            raw = await asyncio.to_thread(core.list_addons, l4d2)
            workshop = [a for a in raw if a.get("source_kind") == "workshop"]
            for addon in raw:
                info = await asyncio.to_thread(core.inspect_vpk, addon["path"])
                addon["title"] = info["title"]
                addon["is_vscript"] = info["is_vscript"]
                addon["category"] = core.categorize(
                    addon["title"] or addon["id"], addon["id"])
                addon["description"] = None
                addon["preview_local"] = None
                addon["_preview_url"] = None
                addon["auto_deps"] = []
                members = []
                is_pack = False
                if addon.get("source_kind") == "local" and workshop:
                    found = await asyncio.to_thread(
                        core.detect_pack_members, addon["path"], workshop)
                    if core.is_modpack(found):
                        members = sorted(found)
                        is_pack = True
                addon["pack_members"] = members
                addon["is_pack"] = is_pack
                addon["type"] = ("PACK" if is_pack else
                                 ("VSCRIPT" if addon["is_vscript"] else "MOD"))

            if not ui.request_is_current(
                    generation, state["_load_generation"], state["_closing"]):
                finish_load_progress()
                return
            state["addons"] = raw
            l4d2_state.reconcile_addon_ids(state, raw)
            state["_disk_ids"] = {addon["id"] for addon in raw}
            state["_disk_snapshot"] = core.addon_snapshot(raw)
            state["_row_cache"].clear()
            state["_render_signature"] = None
            _seed_previews_from_cache()
            await cleanup_orphans_async(l4d2, generation)
            if not ui.request_is_current(
                    generation, state["_load_generation"], state["_closing"]):
                return
            active = await asyncio.to_thread(core.currently_enabled, l4d2)
            if not ui.request_is_current(
                    generation, state["_load_generation"], state["_closing"]):
                return
            state["active_ids"] = set(active)
            sidebar_holder.content = build_sidebar()
            refresh_list()
            return [addon["id"] for addon in raw]

        async def _load():
            try:
                ids = await _scan()
                finish_load_progress()
                if ids is not None and ui.request_is_current(
                        generation, state["_load_generation"], state["_closing"]):
                    await fetch_task(generation, ids)
            except asyncio.CancelledError:
                raise
            except Exception as ex:
                dbg("load ERR %r" % ex)
                if ui.request_is_current(
                        generation, state["_load_generation"], state["_closing"]):
                    notify("No se pudo completar la carga de mods: %s" % ex, "err")
            finally:
                finish_load_progress()
                if generation == state["_load_generation"]:
                    state["fetching"] = False
                    safe_update()
                    if state["_pending_rescan"] and not state["_closing"]:
                        state["_pending_rescan"] = False
                        load_addons()

        try:
            track_task(page.run_task(_load))
        except Exception as ex:
            state["fetching"] = False
            finish_load_progress()
            dbg("load task ERR %r" % ex)
            notify("No se pudo iniciar la carga de mods.", "err")

    def _seed_previews_from_cache():
        cache_d = os.path.join(data_base(os.getcwd()),
                               "L4D2ModLoader", "cache")
        for a in state["addons"]:
            if a.get("preview_local"):
                continue
            hits = glob.glob(os.path.join(cache_d, a["id"] + "_*"))
            if hits:
                a["preview_local"] = hits[0]

    async def fetch_task(generation, ids):
        dbg("fetch_task start (%d addons)" % len(ids))
        try:
            details = await asyncio.to_thread(core.fetch_workshop_details, ids)
        except Exception as ex:
            details = {}
            dbg("fetch ERR %r" % ex)
        dbg("fetch_task details=%d" % len(details))

        if not ui.request_is_current(
                generation, state["_load_generation"], state["_closing"]):
            return
        by_id = {addon["id"]: addon for addon in state["addons"]}
        for aid, detail in details.items():
            addon = by_id.get(aid)
            if not addon:
                continue
            if detail.get("title"):
                addon["title"] = detail["title"]
                addon["category"] = core.categorize(detail["title"], aid)
            addon["description"] = detail.get("description")
            addon["description_raw"] = detail.get("description_raw")
            addon["_preview_url"] = detail.get("preview_url")
        suggestions = await asyncio.to_thread(
            core.suggest_dependencies, [dict(addon) for addon in state["addons"]])
        if not ui.request_is_current(
                generation, state["_load_generation"], state["_closing"]):
            return
        for addon in state["addons"]:
            addon["auto_deps"] = suggestions.get(addon["id"], [])
        state["fetching"] = False
        state["_row_cache"].clear()
        state["_render_signature"] = None
        dbg("fetch_task done, fetching=False")
        if state["preview_id"]:
            previewed = get_addon(state["preview_id"])
            if previewed:
                pane_set(main_pane, previewed)
        refresh_list()

    cleanup_lock = asyncio.Lock()

    async def retire_legacy_glows(l4d2):
        """Los glows ya no existen en el loader: retira los de versiones anteriores.

        Solo se quita el cfg y el bloque que el propio loader creo en
        autoexec.cfg; los glows que traen los modpacks quedan intactos.
        """
        try:
            if not await asyncio.to_thread(l4d2_glows.is_applied, l4d2):
                return
            if await asyncio.to_thread(core.l4d2_running):
                dbg("legacy glows pending: game running")
                return
            if await asyncio.to_thread(l4d2_glows.restore_glows, l4d2, debug_log):
                notify("Se retiraron los glows del loader para no afectar a los modpacks.", "ok")
        except Exception as ex:
            dbg("legacy glows cleanup ERR %r" % ex)

    async def cleanup_orphans_async(l4d2, generation):
        removed, pending, error = [], None, None
        async with cleanup_lock:
            if not ui.request_is_current(
                    generation, state["_load_generation"], state["_closing"]):
                return
            try:
                running = None
                running = await asyncio.to_thread(core.l4d2_running)
                state["_l4d2_was_running"] = running
                if not running:
                    removed = await asyncio.to_thread(core.cleanup_orphans, l4d2, debug_log)
            except Exception as ex:
                if running is None:
                    state["_l4d2_was_running"] = None
                error = ex
                dbg("cleanup ERR %r" % ex)
            try:
                pending = set(await asyncio.to_thread(core.currently_enabled_orphans, l4d2))
            except Exception as ex:
                error = error or ex
            if not ui.request_is_current(
                    generation, state["_load_generation"], state["_closing"]):
                return
            if pending is not None:
                set_pending_cleanup(pending, announce=bool(state["_l4d2_was_running"]))
            if error:
                notify("No se pudo completar la limpieza de huérfanos: %s" % error, "warn")
            elif pending and not state["_l4d2_was_running"]:
                notify("Limpieza parcial: %d addon(s) pendiente(s)." % len(pending), "warn")
            elif removed:
                notify("Se limpiaron %d addon(s) desuscrito(s)." % len(removed), "warn")

    async def watch_workshop():
        while not state["_closing"]:
            await asyncio.sleep(10)
            try:
                if not state["l4d2"]:
                    continue
                await refresh_health_async()
                await _check_game_closed()
                disk_addons = await asyncio.to_thread(
                    core.list_addons, state["l4d2"])
                snapshot = core.addon_snapshot(disk_addons)
                if snapshot != state.get("_disk_snapshot"):
                    dbg("workshop files changed")
                    state["_disk_snapshot"] = snapshot
                    if state["fetching"]:
                        state["_pending_rescan"] = True
                        dbg("fetch in progress, pending rescan")
                    else:
                        load_addons()
            except asyncio.CancelledError:
                return
            except Exception as ex:
                dbg("watch ERR %r" % ex)

    async def _check_game_closed():
        try:
            running_now = await asyncio.to_thread(core.l4d2_running)
        except Exception as ex:
            if state["_l4d2_was_running"] is not None:
                notify("No se pudo comprobar el estado de L4D2.", "warn")
            state["_l4d2_was_running"] = None
            dbg("game status ERR %r" % ex)
            return
        was_running = state["_l4d2_was_running"]
        state["_l4d2_was_running"] = running_now
        if running_now != was_running:
            await refresh_health_async(refresh_running=True)
            sidebar_holder.content = build_sidebar()
            safe_update()
        if not (was_running and not running_now):
            return
        generation, l4d2 = state["_load_generation"], state["l4d2"]
        await cleanup_orphans_async(l4d2, generation)
        active = await asyncio.to_thread(core.currently_enabled, l4d2)
        if ui.request_is_current(generation, state["_load_generation"], state["_closing"]):
            state["active_ids"] = set(active)
            refresh_list()

    def visible_addons(active_ids):
        return ui.visible_addons(
            state["addons"], active_ids, state["favs"],
            view=state["view"], category=(state["category"]
                                        if state["view"] == "mods" else "Todos"),
            query=state["query"], sort_recent=state["sort_recent"],
        )

    def update_counts():
        counts_text.value = "Addons: %d  |  Activos: %d  |  Seleccionados: %d" % (
            len(state["addons"]), len(state["active_ids"]),
            len(state["selected_ids"]))
        footer_selection_text.value = (
            "%d mods seleccionados" % len(state["selected_ids"])
            if state["selected_ids"] else "Sin selección")

    def update_selection_controls():
        selectable = {
            addon["id"] for addon in state["addons"]
            if addon["id"] not in state["active_ids"]
        }
        state["selected_ids"].intersection_update(selectable)
        for aid, row in state["rows"].items():
            if row.checkbox:
                row.checkbox.value = aid in state["selected_ids"]
        selected = bool(state["selected_ids"])
        desmar_btn.visible = selected and state["view"] == "mods"
        desmar_btn.text = "Desmarcar selección (%d)" % len(
            state["selected_ids"])
        if enable_button_ref[0]:
            enable_button_ref[0].disabled = not selected
        update_counts()

    def make_empty_state():
        title, detail = ui.empty_state_message(
            state["view"], (state["category"] if state["view"] == "mods" else "Todos"), state["query"],
            bool(state["addons"]),
        )
        return ft.Container(
            content=ft.Column(
                [
                    ft.Icon(ft.Icons.SEARCH_OFF, size=30, color=TEXT_DIM),
                    ft.Text(title, size=15, weight=ft.FontWeight.W_600,
                            color=TEXT),
                    ft.Text(detail, size=12, color=TEXT_DIM,
                            text_align=ft.TextAlign.CENTER),
                ],
                spacing=6,
                alignment=ft.MainAxisAlignment.CENTER,
                horizontal_alignment=ft.CrossAxisAlignment.CENTER,
            ),
            alignment=ft.Alignment.CENTER,
            padding=36,
        )

    def refresh_list(sync_active=False):
        dbg("refresh_list")

        search_field.visible = True
        filters_row.visible = state["view"] == "mods"
        list_toolbar.visible = state["view"] == "mods"
        preview_panel.visible = True

        if sync_active:
            state["active_ids"] = set(core.currently_enabled(state["l4d2"])) \
                if state["l4d2"] else set()
        active = state["active_ids"]
        addons = visible_addons(active)
        signatures = tuple(
            ui.row_signature(
                addon, addon["id"] in active,
                addon["id"] in state["favs"], state["view"])
            for addon in addons
        )
        render_signature = (
            signatures,
            state["view"], state["category"], state["query"],
            state["sort_recent"],
        )

        if render_signature != state["_render_signature"]:
            rows = {}
            controls = []
            cache = state["_row_cache"]
            for addon, signature in zip(addons, signatures):
                cached = cache.get(addon["id"])
                row = cached[1] if cached and cached[0] == signature else None
                if row is None:
                    is_active = addon["id"] in active
                    in_mods_view = state["view"] == "mods"
                    row = ModRow(
                        addon,
                        on_select=lambda ad: show_preview(ad["id"]),
                        on_toggle=on_toggle,
                        active=is_active,
                        with_checkbox=in_mods_view,
                        checked=addon["id"] in state["selected_ids"],
                        fav=addon["id"] in state["favs"],
                        on_fav=toggle_fav,
                        show_active_badge=in_mods_view,
                        on_hover=preview_hover,
                        on_leave=preview_leave,
                        show_thumbnail=True,
                    )
                    cache[addon["id"]] = (signature, row)
                rows[addon["id"]] = row
                controls.append(row)
            state["rows"] = rows
            list_view.controls = controls if controls else [make_empty_state()]
            state["_render_signature"] = render_signature

        visible_ids = [addon["id"] for addon in addons]
        if state.get("hover_preview_id") not in visible_ids:
            state["hover_preview_id"] = None
        preview_panel.visible = bool(visible_ids)
        if visible_ids:
            target = (state["preview_id"] if state["preview_id"] in visible_ids
                      else visible_ids[0])
            if state["preview_id"] != target:
                state["preview_id"] = target
                pane_set(main_pane, get_addon(target))
        else:
            state["preview_id"] = None
            pane_clear(main_pane, "No hay un addon visible para mostrar")

        for aid, row in state["rows"].items():
            row.set_selected(aid == state["preview_id"])
        update_detail_actions()
        update_selection_controls()
        if remove_button_ref[0]:
            remove_button_ref[0].disabled = not active
        if remove_all_button_ref[0]:
            remove_all_button_ref[0].disabled = not active
        safe_update()

    def on_toggle(addon, value):
        if value:
            state["selected_ids"].add(addon["id"])
            for dependency in effective_deps(addon["id"]):
                dependency_addon = get_addon(dependency)
                if dependency_addon and dependency not in state["active_ids"]:
                    state["selected_ids"].add(dependency)
            removed = _exclude_pack_members(addon)
            if removed:
                notify("El modpack ya incluye %d mod(s) del Workshop: "
                       "se quitaron de la selección." % removed, "warn")
        else:
            state["selected_ids"].discard(addon["id"])
        update_selection_controls()
        safe_update()

    def _exclude_pack_members(addon):
        members = [m for m in (addon.get("pack_members") or [])
                   if m in state["selected_ids"]]
        for member in members:
            state["selected_ids"].discard(member)
        return len(members)

    def search_changed(e):
        value = e.control.value or ""
        dbg("search %r" % value)
        clear_box.visible = bool(value)
        state["_search_generation"] += 1
        generation = state["_search_generation"]
        previous = state.get("_search_task")
        if previous:
            previous.cancel()

        async def _debounced_search():
            try:
                await asyncio.sleep(0.18)
            except asyncio.CancelledError:
                return
            if not ui.request_is_current(
                    generation, state["_search_generation"],
                    state["_closing"]):
                return
            state["query"] = value
            refresh_list()

        try:
            state["_search_task"] = track_task(page.run_task(
                _debounced_search))
        except Exception:
            state["query"] = value
            refresh_list()
        safe_update()

    search_field.on_change = search_changed

    async def require_game_closed():
        if state.get('_checking_game'):
            return False
        generation, game = state['_load_generation'], state['l4d2']
        state['_checking_game'] = True
        try:
            running = await asyncio.to_thread(core.l4d2_running)
            if (state['_closing'] or state['_load_generation'] != generation
                    or state['l4d2'] != game):
                return False
            state["_l4d2_was_running"] = running
        except Exception as ex:
            state["_l4d2_was_running"] = None
            dbg("game status ERR %r" % ex)
            notify("No se pudo comprobar si L4D2 está cerrado. Inténtalo de nuevo.", "err")
            return False
        finally:
            state['_checking_game'] = False
        if running:
            notify("Cierre el juego (Left 4 Dead 2) antes de modificar los addons.",
                   "err")
            return False
        return True

    async def _pick_paths(picker, *, allow_multiple=False,
                          file_type=ft.FilePickerFileType.ANY,
                          allowed_extensions=None, dialog_title=""):
        try:
            kwargs = {
                "allow_multiple": allow_multiple,
                "file_type": file_type,
                "dialog_title": dialog_title,
            }
            if allowed_extensions is not None:
                kwargs["allowed_extensions"] = allowed_extensions
            result = picker.pick_files(**kwargs)
            files = await result if hasattr(result, "__await__") else result
            if files is not None:
                return [getattr(item, "path", "") for item in files
                        if getattr(item, "path", "")]
        except Exception as ex:
            dbg("file picker ERR %r" % ex)
        native = await asyncio.to_thread(
            pick_files_native, dialog_title, allow_multiple, allowed_extensions)
        return native

    def _capture_log(errors):
        def _log(msg):
            debug_log(msg)
            text = str(msg or "").strip()
            if text.startswith("[!]"):
                errors.append(text[3:].strip())
        return _log

    spray_picker = ft.FilePicker()
    try:
        page.services.append(spray_picker)
    except Exception:
        pass

    async def open_spray_dialog(e=None):
        selected = {"path": None}
        name_field = ft.TextField(label="Nombre", width=360, hint_text="mi_spray")
        text_field = ft.TextField(label="Texto del spray", width=360)
        path_field = ft.TextField(
            label="Archivo (PNG, JPG, GIF o VTF)", width=360,
            hint_text="Elige un archivo o pega su ruta aquí")
        remove_bg = ft.Checkbox(label="Quitar fondo", value=False)
        frame_cb = ft.Checkbox(label="Marco", value=False)
        saved_column = ft.Column([], spacing=2)

        def delete_saved_spray(name):
            if l4d2_sprays.delete_spray(name):
                refresh_saved()
                notify("Spray eliminado de Mis sprays.", "ok")

        def refresh_saved():
            saved_column.controls.clear()
            for spray in l4d2_sprays.list_sprays():
                saved_column.controls.append(ft.Row([
                    ft.TextButton(
                        spray["name"],
                        on_click=lambda ev, name=spray["name"]: track_task(
                            page.run_task(equip_spray, name))),
                    ft.IconButton(
                        icon=ft.Icons.DELETE_OUTLINE,
                        icon_color=DANGER,
                        icon_size=16,
                        tooltip="Eliminar spray guardado",
                        on_click=lambda ev, name=spray["name"]: delete_saved_spray(name)),
                ], spacing=4, vertical_alignment=ft.CrossAxisAlignment.CENTER))
            try:
                saved_column.update()
            except Exception:
                pass

        def _sync_source(path):
            selected["path"] = path
            if path and not name_field.value:
                name_field.value = os.path.splitext(os.path.basename(path))[0]

        def on_path_change(ev):
            _sync_source((path_field.value or "").strip().strip('"').strip("'"))

        path_field.on_change = on_path_change

        async def pick_image(ev=None):
            exts = ['png', 'jpg', 'jpeg', 'bmp', 'gif', 'vtf', 'webp',
                    'PNG', 'JPG', 'JPEG', 'BMP', 'GIF', 'VTF', 'WEBP']
            paths = await _pick_paths(
                spray_picker,
                allow_multiple=False,
                file_type=ft.FilePickerFileType.CUSTOM,
                allowed_extensions=exts,
                dialog_title="Elige imagen, GIF o VTF para el spray")
            if paths is None:
                notify("No se pudo abrir el selector; pega la ruta del archivo abajo.", "err")
                return
            if not paths:
                return
            path_field.value = paths[0]
            _sync_source(paths[0])
            try:
                path_field.update()
                name_field.update()
            except Exception:
                pass

        async def create_spray(ev=None):
            src = (selected["path"] or path_field.value or "").strip().strip('"').strip("'")
            if not src:
                notify("Elige una imagen o VTF primero.", "warn")
                return
            if not await require_game_closed():
                return
            spray_name = (name_field.value or "").strip() or os.path.splitext(os.path.basename(src))[0]
            try:
                await asyncio.to_thread(
                    l4d2_sprays.create_spray, src, spray_name,
                    remove_bg.value, text_field.value, frame_cb.value)
            except Exception as ex:
                notify("No se pudo crear el spray: %s" % ex, "err")
                return
            refresh_saved()
            notify("Spray guardado en Mis sprays.", "ok")

        async def equip_spray(name):
            if not state["l4d2"]:
                notify("No se encontró L4D2.", "warn")
                return
            if not await require_game_closed():
                return
            target_name = (name or "").strip()
            src = (selected["path"] or path_field.value or "").strip().strip('"').strip("'")
            if not target_name and src:
                target_name = os.path.splitext(os.path.basename(src))[0]
                name_field.value = target_name
            if not target_name:
                notify("Elige o escribe un nombre de spray primero.", "warn")
                return
            safe = l4d2_sprays._safe_name(target_name)
            saved_names = {item["name"] for item in l4d2_sprays.list_sprays()}
            if safe not in saved_names and src and os.path.isfile(src):
                try:
                    await asyncio.to_thread(
                        l4d2_sprays.create_spray, src, target_name,
                        remove_bg.value, text_field.value, frame_cb.value)
                    refresh_saved()
                except Exception as ex:
                    notify("No se pudo preparar el spray: %s" % ex, "err")
                    return
            errors = []
            ok = await asyncio.to_thread(
                l4d2_sprays.install_spray, state["l4d2"], target_name, _capture_log(errors))
            notify("Spray equipado en el juego." if ok
                   else (errors[-1] if errors else "No se pudo equipar el spray."),
                   "ok" if ok else "err")

        async def remove_spray(ev=None):
            if not state["l4d2"]:
                notify("No se encontró L4D2.", "warn")
                return
            errors = []
            ok = await asyncio.to_thread(
                l4d2_sprays.uninstall_spray, state["l4d2"], _capture_log(errors))
            notify("Spray quitado del juego." if ok
                   else (errors[-1] if errors else "No se pudo quitar el spray."),
                   "ok" if ok else "err")

        content = ft.Column([
            ft.Text("Acepta PNG/JPG, VTF y GIF animado. Equípalo en L4D2.",
                    size=13, color=TEXT_DIM),
            ft.Row([ft.FilledButton(
                "Elegir archivo",
                on_click=lambda e: track_task(page.run_task(pick_image, e))),
                    ], spacing=12),
            path_field,
            name_field,
            text_field,
            ft.Row([remove_bg, frame_cb], spacing=18),
            ft.Row([ft.FilledButton(
                "Crear y guardar",
                on_click=lambda e: track_task(page.run_task(create_spray, e))),
                    ft.TextButton("Equipar seleccionado",
                                  on_click=lambda ev: track_task(page.run_task(
                                      equip_spray, name_field.value))),
                    ft.TextButton("Quitar del juego", on_click=lambda e: track_task(
                        page.run_task(remove_spray, e)))],
                   spacing=8, wrap=True),
            ft.Text("Mis sprays", size=13, weight=ft.FontWeight.W_700,
                    color=TEXT),
            saved_column,
        ], spacing=10, tight=True)
        dlg = ft.AlertDialog(
            content=content, modal=True, bgcolor=SURFACE_2,
            content_padding=18,
            actions=[ft.TextButton("Cerrar", on_click=lambda ev: close_dlg(dlg))],
        )
        refresh_saved()
        show_dlg(dlg)

    async def open_tools_dialog(e=None):
        color_field = ft.TextField(label="Color de mira (R G B)", value="255 255 255",
                                   width=220)
        thickness = ft.TextField(label="Grosor", value="1", width=110)
        alpha = ft.TextField(label="Opacidad", value="255", width=110)
        glow_preset = ft.Dropdown(
            label="Glows",
            value="default",
            options=[ft.dropdown.Option("default", "Por defecto"),
                     ft.dropdown.Option("green", "Verde"),
                     ft.dropdown.Option("red", "Rojo"),
                     ft.dropdown.Option("off", "Apagados")],
            width=200)
        autoexec_preset_dd = ft.Dropdown(
            label="Preset de autoexec",
            value="none",
            options=[ft.dropdown.Option("none", "Solo mira y glows"),
                     ft.dropdown.Option("versus_comp", "Versus Competitivo (FPS + Red)"),
                     ft.dropdown.Option("clarity", "Audio y Visibilidad"),
                     ft.dropdown.Option("rates", "Red básica (rates)")],
            width=240)
        binds_field = ft.TextField(
            label="Binds (una por línea)", multiline=True, min_lines=3,
            value='bind "t" "impulse 201"', width=440)

        def add_useful_binds(ev=None):
            existing = [line.strip() for line in (binds_field.value or "").splitlines() if line.strip()]
            for line in l4d2_tools.USEFUL_BINDS:
                if line not in existing:
                    existing.append(line)
            binds_field.value = "\n".join(existing)
            try:
                binds_field.update()
            except Exception:
                pass

        async def apply_tools(ev=None):
            if not state["l4d2"]:
                notify("No se encontró L4D2.", "warn")
                return
            if not await require_game_closed():
                return
            try:
                rgb = tuple(int(part) for part in color_field.value.split())
                if len(rgb) != 3 or any(value < 0 or value > 255 for value in rgb):
                    raise ValueError("Color invalido")
                settings = l4d2_tools.autoexec_preset(autoexec_preset_dd.value or "none")
                settings.update(l4d2_tools.crosshair_settings(
                    rgb, int(alpha.value or 255), int(thickness.value or 1)))
                settings.update(l4d2_tools.glow_settings(
                    glow_preset.value != "off",
                    'default' if glow_preset.value == 'off' else glow_preset.value))
                ok = await asyncio.to_thread(
                    l4d2_tools.set_values, state["l4d2"], settings, debug_log)
                if ok:
                    binds = [line.strip() for line in binds_field.value.splitlines()]
                    ok = await asyncio.to_thread(
                        l4d2_tools.set_binds, state["l4d2"], binds, debug_log)
            except Exception as ex:
                notify("No se pudo aplicar: %s" % ex, "err")
                return
            notify("Mira, glows, preset y binds aplicados." if ok
                   else "No se pudieron aplicar las herramientas.",
                   "ok" if ok else "err")

        async def restore_tools(ev=None):
            if not state["l4d2"]:
                notify("No se encontró L4D2.", "warn")
                return
            ok = await asyncio.to_thread(
                l4d2_tools.restore, state["l4d2"], debug_log)
            notify("autoexec.cfg restaurado." if ok
                   else "No se pudo restaurar autoexec.cfg.", "ok" if ok else "err")

        content = ft.Column([
            ft.Text("Cambia la mira, los glows, presets de rendimiento/red y binds "
                    "sin borrar tus comandos del autoexec.", size=13, color=TEXT_DIM),
            ft.Row([color_field, thickness, alpha], spacing=8, wrap=True),
            ft.Row([glow_preset, autoexec_preset_dd], spacing=8, wrap=True),
            binds_field,
            ft.Row([ft.FilledButton(
                "Aplicar",
                on_click=lambda e: track_task(page.run_task(apply_tools, e))),
                    ft.TextButton("Añadir binds útiles", on_click=add_useful_binds),
                    ft.TextButton("Restaurar autoexec", on_click=lambda e: track_task(
                        page.run_task(restore_tools, e)))],
                   spacing=8, wrap=True),
        ], spacing=10, tight=True)
        dlg = ft.AlertDialog(
            content=content, modal=True, bgcolor=SURFACE_2,
            content_padding=18,
            actions=[ft.TextButton("Cerrar", on_click=lambda ev: close_dlg(dlg))],
        )
        show_dlg(dlg)

    menu_picker = ft.FilePicker()
    try:
        page.services.append(menu_picker)
    except Exception:
        pass

    async def open_menu_dialog(e=None):
        images = []
        selected_text = ft.Text("Ninguna imagen seleccionada", size=12,
                                color=TEXT_DIM)
        paths_field = ft.TextField(
            label="Rutas de imágenes (opcional, separadas por ;)", width=360,
            hint_text="Elige con el botón o pega la ruta aquí")
        status_text = ft.Text("", size=12, color=TEXT_DIM)

        def refresh():
            if not state["l4d2"]:
                status_text.value = "No se detectó Left 4 Dead 2."
            else:
                info = l4d2_menu.status(state["l4d2"])
                status_text.value = (
                    "Fondo instalado: %d imagen(es), %d vídeo(s) apartado(s)."
                    % (len(info['images']), info['videos_hidden'])
                    if info['installed'] else
                    "Fondo original: 5 vídeos del menú activos.")
                if info['needs_repair']:
                    status_text.value = "El fondo necesita reparación. Pulsa Reparar fondo."
            try:
                status_text.update()
            except Exception:
                pass

        async def pick_images(ev=None):
            exts = ['png', 'jpg', 'jpeg', 'bmp', 'webp', 'tga',
                    'PNG', 'JPG', 'JPEG', 'BMP', 'WEBP', 'TGA']
            paths = await _pick_paths(
                menu_picker,
                allow_multiple=True,
                file_type=ft.FilePickerFileType.CUSTOM,
                allowed_extensions=exts,
                dialog_title="Elige hasta 5 imágenes para el menú")
            if paths is None:
                notify("No se pudo abrir el selector; pega la ruta de la imagen abajo.", "err")
                return
            if not paths:
                return
            images[:] = paths[:5]
            paths_field.value = "; ".join(images)
            selected_text.value = '%d imagen(es) seleccionada(s)' % len(images)
            try:
                paths_field.update()
                selected_text.update()
            except Exception:
                pass

        async def install_menu(ev=None):
            if not state["l4d2"]:
                notify("No se encontró L4D2.", "warn")
                return
            chosen = list(images)
            if not chosen and (paths_field.value or "").strip():
                chosen = [p.strip().strip('"').strip("'")
                          for p in paths_field.value.split(";") if p.strip()][:5]
            if not chosen:
                notify("Elige al menos una imagen.", "warn")
                return
            if not await require_game_closed():
                return
            errors = []
            ok = await asyncio.to_thread(
                l4d2_menu.install_backgrounds, state["l4d2"], chosen, _capture_log(errors))
            refresh()
            notify("Fondo del menú instalado. Reinicia L4D2 para verlo." if ok
                   else (errors[-1] if errors else "No se pudo instalar el fondo."),
                   "ok" if ok else "err")

        async def repair_menu(ev=None):
            if not state["l4d2"] or not await require_game_closed():
                return
            errors = []
            ok = await asyncio.to_thread(
                l4d2_menu.repair_backgrounds, state["l4d2"], _capture_log(errors))
            refresh()
            notify("Fondo reparado. Reinicia L4D2." if ok else
                   (errors[-1] if errors else "No se pudo reparar el fondo."),
                   "ok" if ok else "err")

        async def restore_menu(ev=None):
            if not state["l4d2"]:
                notify("No se encontró L4D2.", "warn")
                return
            errors = []
            ok = await asyncio.to_thread(
                l4d2_menu.restore, state["l4d2"], _capture_log(errors))
            refresh()
            notify("Fondo original restaurado. Reinicia L4D2." if ok
                   else (errors[-1] if errors else "No se pudo restaurar el fondo."),
                   "ok" if ok else "err")

        content = ft.Column([
            ft.Text("Pon tus imágenes en el menú de L4D2. Se apartan los "
                    "vídeos originales y se pueden restaurar.", size=13,
                    color=TEXT_DIM),
            ft.Row([ft.FilledButton(
                "Elegir imágenes",
                on_click=lambda e: track_task(page.run_task(pick_images, e))),
                selected_text], spacing=12),
            paths_field,
            status_text,
            ft.Row([ft.FilledButton(
                "Instalar fondo",
                on_click=lambda e: track_task(page.run_task(install_menu, e))),
                    ft.TextButton("Reparar fondo", on_click=lambda e: track_task(
                        page.run_task(repair_menu, e))),
                    ft.TextButton("Restaurar original", on_click=lambda e: track_task(
                        page.run_task(restore_menu, e)))], spacing=8),
        ], spacing=12, tight=True)
        dlg = ft.AlertDialog(
            content=content, modal=True, bgcolor=SURFACE_2,
            content_padding=18,
            actions=[ft.TextButton("Cerrar", on_click=lambda ev: close_dlg(dlg))],
        )
        refresh()
        show_dlg(dlg)

    async def sync_active_state(game, generation):
        try:
            active = set(await asyncio.to_thread(core.currently_enabled, game))
        except Exception as ex:
            notify('No se pudo releer el estado de addons: %s' % ex, 'err')
            return False
        if (state['_closing'] or state['_load_generation'] != generation
                or state['l4d2'] != game):
            return False
        state['active_ids'] = active
        refresh_list()
        return True

    def win_size():
        w = getattr(page, "width", None) or 1040.0
        h = getattr(page, "height", None) or 680.0
        return float(w), float(h)

    def dialog_metrics():
        ww, wh = win_size()
        dw = max(480.0, min(700.0, ww * 0.48))
        img_h = max(110.0, min(140.0, wh * 0.20))
        list_h = max(150.0, min(340.0, wh - 320 - img_h))
        return dw, img_h, list_h

    def show_progress(title, subtitle):
        cnt = progress_dialog_content(title, subtitle)
        dlg = ft.AlertDialog(content=cnt, actions=[], modal=True)
        progress = {"content": cnt, "dialog": dlg, "closed": False}
        show_dlg(dlg)
        animate_display(cnt)
        return progress

    def close_progress(progress):
        if not progress or progress.get("closed"):
            return
        progress["closed"] = True
        if progress.get("content"):
            close_dialog_anim(progress["content"])

    async def do_enable(e):
        if not await require_game_closed():
            return
        chosen = [a for a in state["addons"]
                  if a["id"] in state["selected_ids"]
                  and a["id"] not in state["active_ids"]]
        if not chosen:
            notify("Seleccione al menos un addon para habilitar.", "warn")
            return

        _dw, _img_h, _list_h = dialog_metrics()
        _dw = max(640.0, min(780.0, win_size()[0] * 0.70))
        _img_h = max(120.0, min(148.0, win_size()[1] * 0.21))
        pane = make_pane(int(_img_h), 230, page, desc_lines=0)
        hov = make_hover(pane)
        leave = make_leave(pane)
        extra_deps = {}
        rows = []
        seen_ids = set()
        vscripts = []

        def add_row(a, is_dep, parents=None):
            if a["id"] in seen_ids:
                return
            seen_ids.add(a["id"])
            if a["is_vscript"]:
                vscripts.append(a)
            extra = None
            if parents:
                extra = "Requisito de: " + ", ".join(parents)
            row, box = dialog_row(a, with_checkbox=True, value=True,
                                  check_cb=lambda ad, v: None, on_hover=hov,
                                  on_leave=leave, extra_meta=extra,
                                  compact=True)
            rows.append((a, box))
            pane_rows.append(row)

        pane_rows = []
        for a in chosen:
            add_row(a, False)
            for d in effective_deps(a["id"]):
                da = get_addon(d)
                if not da or da["id"] in state["active_ids"]:
                    continue
                extra_deps.setdefault(d, []).append(
                    a.get("title") or a["id"])
        for d, parents in extra_deps.items():
            da = get_addon(d)
            if da:
                add_row(da, True, parents)

        n_deps = len(extra_deps)
        pack_addons = [a for a in chosen if a.get("is_pack")]
        pack_members = set()
        for pack in pack_addons:
            pack_members.update(pack.get("pack_members") or [])
        banner = None
        if pack_addons:
            names = ", ".join((a.get("title") or a["id"]) for a in pack_addons)
            banner = ft.Container(
                content=ft.Text(
                    "El modpack %s ya incluye %d mod(s) del Workshop.\n"
                    "Se activara solo el modpack y se desactivaran esos mods."
                    % (names, len(pack_members)),
                    size=11, color=ACCENT),
                bgcolor=ACCENT_SOFT,
                border=ft.Border.all(1, ACCENT),
                border_radius=8,
                padding=ft.Padding.symmetric(horizontal=10, vertical=8),
            )
        if vscripts:
            names = _short_names(vscripts)
            vscript_banner = ft.Container(
                content=ft.Text(
                    "Los VScripts NO funcionan con este método de habilitación;\n"
                    "se omitirán: " + names,
                    size=11, color=AMBER),
                bgcolor=AMBER_SOFT,
                border=ft.Border.all(1, AMBER),
                border_radius=8,
                padding=ft.Padding.symmetric(horizontal=10, vertical=8),
            )
            if banner is None:
                banner = vscript_banner
            else:
                banner = ft.Column([banner, vscript_banner], spacing=8)

        def confirm_enable():
            sel_ids = [a["id"] for a, box in rows if box and box.value]
            if not sel_ids:
                close_dialog_anim(cnt, pane)
                notify("Ningún addon seleccionado.", "warn")
                return
            final_ids = core.resolve_deps(sel_ids, deps_map_all())
            compat_addons, omitted = [], 0
            for i in final_ids:
                da = get_addon(i)
                if not da:
                    continue
                if da["is_vscript"]:
                    omitted += 1
                else:
                    compat_addons.append(da)
            packs = [a for a in compat_addons if a.get("is_pack")]
            members = set()
            for pack in packs:
                members.update(pack.get("pack_members") or [])
            compat_addons = [a for a in compat_addons
                             if not a.get("is_pack") and a["id"] not in members]
            if not compat_addons and not packs:
                close_dialog_anim(cnt, pane)
                notify("Ningún addon compatible seleccionado.", "warn")
                return
            close_dlg(dlg)
            progress = show_progress(
                "Activando addons...",
                "Aplicando la selección en la configuración de L4D2.",
            )

            async def _run_enable():
                try:
                    await save_last_config_async("Antes de habilitar addons", state["l4d2"])
                    ok = True
                    if compat_addons:
                        ok = await asyncio.to_thread(
                            core.enable, state["l4d2"], compat_addons, debug_log)
                    for pack in packs:
                        if not ok:
                            break
                        ok = await asyncio.to_thread(
                            core.apply_pack, state["l4d2"], dict(pack),
                            list(pack.get("pack_members") or []), debug_log)
                except Exception as ex:
                    ok = False
                    dbg("enable async ERR %r" % ex)
                if state["_closing"]:
                    return
                close_progress(progress)
                if ok:
                    for c in compat_addons + packs:
                        state["selected_ids"].discard(c["id"])
                    try:
                        if state["l4d2"]:
                            state["active_ids"] = set(await asyncio.to_thread(
                                core.currently_enabled, state["l4d2"]))
                    except Exception as ex:
                        dbg("active ids ERR %r" % ex)
                    await refresh_health_async()
                    refresh_list()
                    total = len(compat_addons) + len(packs)
                    msg = "%s habilitado%s correctamente" % (
                        _quant(total, "addon", "addons"),
                        "" if total == 1 else "s")
                    if packs:
                        msg += "  ·  %d modpack(s)" % len(packs)
                    if omitted:
                        msg += "  ·  %d VScript omitido(s)" % omitted
                    notify(msg, "ok")
                else:
                    notify("No se pudieron habilitar los addons", "err")

            try:
                track_task(page.run_task(_run_enable))
            except Exception as ex:
                dbg("enable task ERR %r" % ex)
                close_progress(progress)
                notify("No se pudieron habilitar los addons", "err")

        sub = ("Se incluye %d dependencia automáticamente." % n_deps
               if n_deps == 1 else
               "Se incluyen %d dependencias automáticamente." % n_deps
               ) if n_deps else None
        if pane_rows:
            pane_set(pane, rows[0][0])
        cnt = enable_dialog_content(
            pane_rows, pane, len(rows), n_deps, banner=banner,
            height=int(_list_h), width=int(_dw),
            current_addon=rows[0][0] if rows else None)
        dlg = ft.AlertDialog(
            content=cnt,
            actions=[
                ft.TextButton("Cancelar",
                              on_click=lambda ev: close_dialog_anim(cnt, pane)),
                ft.FilledButton("Habilitar", on_click=lambda ev: confirm_enable(),
                                style=ft.ButtonStyle(bgcolor=ACCENT, color=BG,
                                                    shape=ft.RoundedRectangleBorder(radius=8))),
            ],
            modal=True,
            bgcolor=SURFACE_2,
            content_padding=0,
            actions_padding=ft.Padding.only(left=22, right=22, bottom=18, top=4),
            shape=ft.RoundedRectangleBorder(radius=16),
        )

        show_dlg(dlg)
        animate_display(cnt)

    def _short_names(addons, maxn=4):
        names = ", ".join((a.get("title") or a["id"]) for a in addons[:maxn])
        if len(addons) > maxn:
            names += ", ..."
        return names

    async def do_quitar_addon(e):
        if not await require_game_closed():
            return
        act = [a for a in state["addons"] if a["id"] in state["active_ids"]]
        if not act:
            notify("No hay addons activos para quitar.", "warn")
            return
        checked = set()

        _dw, _img_h, _list_h = dialog_metrics()
        _dw = max(640.0, min(780.0, win_size()[0] * 0.70))
        _img_h = max(120.0, min(148.0, win_size()[1] * 0.21))
        pane = make_pane(int(_img_h), 230, page, desc_lines=0)
        hov = make_hover(pane)
        leave = make_leave(pane)
        remove_list = ft.ListView(height=int(_list_h), spacing=6,
                                  scroll=ft.ScrollMode.AUTO)
        selected_count = count_badge("0 seleccionados", AMBER)
        visible_count = ft.Text("", size=11, color=TEXT_DIM)
        remove_button_ref_local = [None]

        def update_remove_controls():
            n = len(checked)
            selected_count.content.value = _quant(
                n, "seleccionado", "seleccionados")
            selected_count.bgcolor = ACCENT if n else AMBER_SOFT
            selected_count.border = None if n else ft.Border.all(1, AMBER)
            selected_count.content.color = BG if n else AMBER
            if remove_button_ref_local[0]:
                remove_button_ref_local[0].disabled = not bool(checked)

        def toggle(ad, val):
            (checked.add if val else checked.discard)(ad["id"])
            update_remove_controls()
            safe_update()

        def empty_remove_state(query):
            message = ("No hay coincidencias para quitar."
                       if query.strip() else "No hay addons activos visibles.")
            detail = ("Prueba otro nombre o ID."
                      if query.strip() else
                      "Los addons activos aparecerán aquí.")
            return ft.Container(
                content=ft.Column(
                    [
                        ft.Icon(ft.Icons.SEARCH_OFF, size=28, color=TEXT_DIM),
                        ft.Text(message, size=13,
                                weight=ft.FontWeight.W_600, color=TEXT),
                        ft.Text(detail, size=11, color=TEXT_DIM,
                                text_align=ft.TextAlign.CENTER),
                    ],
                    spacing=6,
                    alignment=ft.MainAxisAlignment.CENTER,
                    horizontal_alignment=ft.CrossAxisAlignment.CENTER,
                ),
                alignment=ft.Alignment.CENTER,
                padding=24,
            )

        def rebuild_remove_rows(query=""):
            matches = ui.filter_addons_by_name(act, query)
            visible_count.value = "%d visible%s" % (
                len(matches), "" if len(matches) == 1 else "s")
            if matches:
                rows = []
                for addon in matches:
                    row, _box = dialog_row(
                        addon,
                        with_checkbox=True,
                        value=addon["id"] in checked,
                        check_cb=toggle,
                        on_hover=hov,
                        on_leave=leave,
                        compact=True,
                        show_status=False,
                    )
                    rows.append(row)
                remove_list.controls = rows
                current_ids = {addon["id"] for addon in matches}
                if pane["current_id"] not in current_ids:
                    pane_set(pane, matches[0])
            else:
                remove_list.controls = [empty_remove_state(query)]
                pane_clear(pane, "No hay un addon activo para mostrar")
            update_remove_controls()

        def search_remove_changed(e):
            rebuild_remove_rows(e.control.value or "")
            safe_update()

        remove_search = ft.TextField(
            hint_text="Buscar addon activo por nombre o ID...",
            border_color=BORDER,
            focused_border_color=DANGER,
            color=TEXT,
            hint_style=ft.TextStyle(color=TEXT_DIM),
            border_radius=8,
            height=42,
            content_padding=10,
            prefix_icon=ft.Icons.SEARCH,
            on_change=search_remove_changed,
        )

        pane["title"].size = 15
        pane["title"].weight = ft.FontWeight.W_700
        pane["meta"].size = 11
        backdrop_height = int(pane["height"] + 42)
        pane["backdrop_layer"] = ft.Container(
            width=int(_dw) - 36,
            height=backdrop_height,
            opacity=1.0,
        )
        remove_overlay = ft.Container(
            width=int(_dw) - 36,
            height=backdrop_height,
            gradient=ft.LinearGradient(
                begin=ft.Alignment(-1, 0),
                end=ft.Alignment(1, 0),
                colors=["#11131AF2", "#11131AC8", "#11131A96"],
            ),
        )
        remove_wash = ft.Container(
            width=int(_dw) - 36,
            height=backdrop_height,
            gradient=ft.LinearGradient(
                begin=ft.Alignment(-1, -1),
                end=ft.Alignment(1, 1),
                colors=["#55351D24", "#0011131A", "#3311131A"],
            ),
            opacity=0.82,
        )
        top = ft.Container(
            content=ft.Stack(
                [
                    pane["backdrop_layer"],
                    remove_wash,
                    remove_overlay,
                    ft.Container(
                        content=ft.Row(
                            [
                                ft.Container(
                                    content=pane["img"],
                                    bgcolor="#0E0F15",
                                    border=ft.Border.all(1, BORDER),
                                    border_radius=8,
                                    padding=8,
                                ),
                                ft.Container(
                                    content=ft.Column(
                                        [
                                            pane["title"],
                                            pane["meta"],
                                            ft.Row(
                                                [
                                                    count_badge(_quant(
                                                        len(act), "activo",
                                                        "activos"), AMBER),
                                                    selected_count,
                                                ],
                                                spacing=8,
                                                wrap=True,
                                            ),
                                            ft.Row(
                                                [
                                                    ft.Icon(
                                                        ft.Icons.INFO_OUTLINE,
                                                        size=16,
                                                        color=TEXT_DIM),
                                                    ft.Text(
                                                        "Pasa el mouse por un "
                                                        "addon para revisar su "
                                                        "preview antes de "
                                                        "quitarlo.",
                                                        size=12,
                                                        color=TEXT_DIM,
                                                        max_lines=2,
                                                        overflow=ft.TextOverflow.ELLIPSIS,
                                                        expand=True,
                                                    ),
                                                ],
                                                spacing=8,
                                                vertical_alignment=ft.CrossAxisAlignment.CENTER,
                                            ),
                                        ],
                                        spacing=8,
                                    ),
                                    expand=True,
                                    padding=ft.Padding.only(left=10, top=2),
                                ),
                            ],
                            spacing=12,
                            vertical_alignment=ft.CrossAxisAlignment.START,
                        ),
                        padding=12,
                    ),
                ],
                width=int(_dw) - 36,
                height=backdrop_height,
            ),
            bgcolor="#11131A",
            border=ft.Border.all(1, "#4B2F36"),
            border_radius=8,
            clip_behavior=ft.ClipBehavior.HARD_EDGE,
        )

        cnt = dialog_shell(
            ft.Column(
                [
                    modal_header(ft.Icons.REMOVE_CIRCLE_OUTLINE,
                                 "Quitar addons",
                                 "Selecciona solo lo que dejará de cargarse.",
                                 DANGER),
                    top,
                    remove_search,
                    ft.Row(
                        [
                            ft.Text("Addons activos", size=12,
                                    weight=ft.FontWeight.W_700, color=TEXT),
                            ft.Container(expand=True),
                            visible_count,
                        ],
                        spacing=8,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    ft.Container(
                        content=remove_list,
                        border=ft.Border.all(1, BORDER),
                        border_radius=8,
                        padding=6,
                        bgcolor="#111116",
                    ),
                ],
                spacing=12,
            ),
            int(_dw),
            padded=True,
        )

        def confirm_quit():
            if not checked:
                notify("Seleccione al menos un addon para quitar.", "warn")
                return
            ids = list(checked)
            extra = deps_sin_uso(ids)
            total = sorted(set(ids) | set(extra))
            game, generation = state['l4d2'], state['_load_generation']
            close_dlg(dlg)
            progress = show_progress(
                "Quitando addons...",
                "Actualizando la configuración activa de L4D2.",
            )

            async def _run_disable():
                try:
                    await save_last_config_async("Antes de quitar addons", game)
                    ok = await asyncio.to_thread(
                        core.disable, game, total, debug_log)
                except Exception as ex:
                    ok = False
                    dbg("disable async ERR %r" % ex)
                if state["_closing"]:
                    return
                close_progress(progress)
                if not await sync_active_state(game, generation):
                    return
                if ok:
                    state["selected_ids"].difference_update(total)
                    refresh_list()
                    msg = "%s deshabilitado%s" % (
                        _quant(len(total), "addon", "addons"),
                        "" if len(total) == 1 else "s")
                    if extra:
                        msg += "  ·  %s sin uso" % _quant(
                            len(extra), "requisito", "requisitos")
                    notify(msg, "ok")
                else:
                    notify("Desactivación incompleta. Se actualizó el estado real de los addons.", "err")

            try:
                track_task(page.run_task(_run_disable))
            except Exception as ex:
                dbg("disable task ERR %r" % ex)
                close_progress(progress)
                notify("No se pudieron quitar los addons", "err")

        remove_button_ref_local[0] = ft.FilledButton(
            "Quitar",
            icon=ft.Icons.REMOVE_CIRCLE_OUTLINE,
            on_click=lambda ev: confirm_quit(),
            disabled=True,
            style=ft.ButtonStyle(bgcolor=DANGER, color=BG,
                                 shape=ft.RoundedRectangleBorder(radius=8)),
        )

        rebuild_remove_rows()
        dlg = ft.AlertDialog(
            content=cnt,
            actions=[
                ft.TextButton("Cancelar",
                              on_click=lambda ev: close_dialog_anim(cnt, pane)),
                remove_button_ref_local[0],
            ],
            modal=True,
            bgcolor=SURFACE_2,
            content_padding=0,
            actions_padding=ft.Padding.only(left=22, right=22, bottom=18, top=4),
            shape=ft.RoundedRectangleBorder(radius=16),
        )

        show_dlg(dlg)
        animate_display(cnt)

    async def do_quitar_todos(e):
        if not await require_game_closed():
            return
        n = len(state["active_ids"])
        if not n:
            notify("No hay addons activos para quitar.", "warn")
            return

        cnt = confirm_dialog_content(
            ft.Icons.DELETE_SWEEP,
            "Quitar todos los activos",
            "Se deshabilitarán todos los addons cargados por el loader.",
            [
                "Se quitarán %s." % _quant(n, "addon activo", "addons activos"),
                "Volverán a estar disponibles en la vista Mods.",
                "No se borrarán los VPK originales de Workshop.",
            ],
            width=450,
            color=DANGER,
        )

        dlg = ft.AlertDialog(
            content=cnt,
            actions=[
                ft.TextButton("Cancelar", on_click=lambda ev: close_dialog_anim(cnt)),
                ft.FilledButton("Quitar todos", on_click=lambda ev: confirm_quit_all(),
                                style=ft.ButtonStyle(bgcolor=DANGER, color=BG,
                                                     shape=ft.RoundedRectangleBorder(radius=8))),
            ],
            modal=True,
        )

        def confirm_quit_all():
            ids = list(state["active_ids"])
            game, generation = state['l4d2'], state['_load_generation']
            close_dlg(dlg)
            progress = show_progress(
                "Quitando addons...",
                "Deshabilitando todos los addons activos.",
            )

            async def _run_disable_all():
                try:
                    await save_last_config_async("Antes de quitar todos", game)
                    ok = await asyncio.to_thread(
                        core.disable, game, ids, debug_log)
                except Exception as ex:
                    ok = False
                    dbg("disable all async ERR %r" % ex)
                if state["_closing"]:
                    return
                close_progress(progress)
                if not await sync_active_state(game, generation):
                    return
                if ok:
                    state["selected_ids"].difference_update(ids)
                    refresh_list()
                    notify("%s deshabilitado%s" % (
                        _quant(len(ids), "addon", "addons"),
                        "" if len(ids) == 1 else "s"), "ok")
                else:
                    notify("Desactivación incompleta. Se actualizó el estado real de los addons.", "err")

            try:
                track_task(page.run_task(_run_disable_all))
            except Exception as ex:
                dbg("disable all task ERR %r" % ex)
                close_progress(progress)
                notify("No se pudieron quitar los addons", "err")

        show_dlg(dlg)
        animate_display(cnt)

    async def export_preset_json(name):
        ids = (state["presets"] or {}).get(name)
        if not ids:
            notify("El preset está vacío.", "warn")
            return
        payload = json.dumps({"name": name, "addons": list(ids)},
                             ensure_ascii=False, indent=2)
        if await copy_text_to_clipboard(page, payload, log=dbg):
            notify("Preset '%s' copiado al portapapeles (JSON)." % name, "ok")
        else:
            notify("No se pudo copiar el preset.", "err")

    async def import_preset_json(ev=None):
        paths = await _pick_paths(
            spray_picker,
            allow_multiple=False,
            file_type=ft.FilePickerFileType.CUSTOM,
            allowed_extensions=["json", "JSON"],
            dialog_title="Importar preset (modpack .json)")
        if not paths:
            return
        try:
            with open(paths[0], encoding="utf-8") as file:
                data = json.load(file)
            if isinstance(data, dict) and isinstance(data.get("addons"), list):
                name = str(data.get("name") or "").strip() or os.path.splitext(
                    os.path.basename(paths[0]))[0]
                addons = [str(x) for x in data["addons"] if str(x).strip()]
            else:
                raise ValueError("Formato de preset inválido")
            if not addons:
                raise ValueError("El preset no tiene addons")
        except Exception as ex:
            notify("No se pudo importar el preset: %s" % ex, "err")
            return
        previous = dict(state["presets"])
        state["presets"][name] = addons
        if not save_config_file("presets.json", state["presets"]):
            state["presets"] = previous
            notify("No se pudo guardar el preset importado.", "err")
            return
        hide_card()
        open_presets(None)
        notify("Preset '%s' importado (%d addons)." % (name, len(addons)), "ok")

    def open_presets(e):
        rows = []
        for name, ids in (state["presets"] or {}).items():
            r = ft.Container(
                content=ft.Row(
                    [
                        ft.Column(
                            [
                                ft.Text(name, size=13, color=TEXT,
                                        weight=ft.FontWeight.W_600,
                                        max_lines=1,
                                        overflow=ft.TextOverflow.ELLIPSIS),
                                ft.Text(_quant(len(ids), "addon", "addons"),
                                        size=11, color=TEXT_DIM),
                            ],
                            spacing=2,
                            expand=True,
                        ),
                        ft.TextButton("Aplicar",
                                      on_click=lambda ev, n=name: use_preset(n),
                                      style=ft.ButtonStyle(color=ACCENT)),
                        ft.IconButton(
                            icon=ft.Icons.CONTENT_COPY,
                            icon_color=TEXT_DIM,
                            icon_size=16,
                            tooltip="Copiar JSON del preset",
                            on_click=lambda ev, n=name: track_task(
                                page.run_task(export_preset_json, n))),
                        ft.TextButton("Quitar",
                                      on_click=lambda ev, n=name: remove_preset(n),
                                      style=ft.ButtonStyle(color=DANGER)),
                    ],
                    spacing=6,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
                padding=ft.Padding.symmetric(horizontal=12, vertical=9),
                bgcolor=SURFACE,
                border=ft.Border.all(1, BORDER),
                border_radius=8,
            )
            rows.append(r)
        if not rows:
            rows.append(ft.Container(
                content=ft.Column(
                    [
                        ft.Icon(ft.Icons.SAVE_OUTLINED, size=24,
                                color=TEXT_DIM),
                        ft.Text("Sin presets guardados", size=13,
                                color=TEXT,
                                weight=ft.FontWeight.W_600),
                        ft.Text("Selecciona addons y guarda una combinación "
                                "para usarla después.",
                                size=11, color=TEXT_DIM,
                                text_align=ft.TextAlign.CENTER),
                    ],
                    spacing=6,
                    horizontal_alignment=ft.CrossAxisAlignment.CENTER,
                ),
                height=118,
                alignment=ft.Alignment.CENTER,
            ))
        tf = ft.TextField(hint_text="Nombre del preset...", height=40,
                          border_color=BORDER, focused_border_color=ACCENT,
                          color=TEXT, hint_style=ft.TextStyle(color=TEXT_DIM),
                          border_radius=8, content_padding=10)
        list_height = min(230, max(120, 56 * max(len(rows), 1)))
        card = ft.Container(
            content=ft.Column(
                [
                    ft.Row(
                        [
                            ft.Container(
                                content=modal_header(
                                    ft.Icons.SAVE_OUTLINED,
                                    "Presets",
                                    "Un modpack deja activos solo sus addons.",
                                    ACCENT),
                                expand=True,
                            ),
                            ft.IconButton(
                                icon=ft.Icons.CLOSE,
                                icon_color=TEXT_DIM,
                                tooltip="Cerrar",
                                on_click=lambda ev: hide_card(),
                            ),
                        ],
                        spacing=8,
                        vertical_alignment=ft.CrossAxisAlignment.START,
                    ),
                    ft.Container(
                        content=ft.ListView(rows, height=list_height, spacing=6,
                                            scroll=ft.ScrollMode.AUTO),
                        bgcolor="#111116",
                        border=ft.Border.all(1, BORDER),
                        border_radius=8,
                        padding=6,
                    ),
                    tf,
                    ft.Row([
                        ft.FilledButton(
                            "Guardar selección (%d)" % len(state["selected_ids"]),
                            icon=ft.Icons.SAVE_OUTLINED,
                            on_click=lambda ev: save_preset(tf),
                            disabled=not state["selected_ids"],
                            style=ft.ButtonStyle(bgcolor=ACCENT, color=BG,
                                                 shape=ft.RoundedRectangleBorder(radius=8))),
                        ft.TextButton(
                            "Importar JSON",
                            icon=ft.Icons.UPLOAD_FILE,
                            on_click=lambda ev: track_task(
                                page.run_task(import_preset_json, ev))),
                    ], spacing=8, wrap=True),
                ],
                spacing=12,
                tight=True,
            ),
            width=430,
            bgcolor=SURFACE_2,
            border_radius=8,
            padding=18,
            border=ft.Border.all(1, BORDER),
        )
        show_card(card)

    def save_preset(tf):
        if not state["selected_ids"]:
            notify("Seleccione al menos un addon para guardar el preset.", "warn")
            return
        name = (tf.value or "").strip() or ("Preset %d" % (
            len(state["presets"]) + 1))
        n = len(state["selected_ids"])
        presets = dict(state["presets"])
        presets[name] = sorted(state["selected_ids"])
        if not save_config_file("presets.json", presets):
            notify("No se pudo guardar el preset.", "err")
            return
        state["presets"] = presets
        state["selected_ids"].clear()
        hide_card()
        refresh_list()
        notify("Preset '%s' guardado (%s) · selección desmarcada." % (
            name, _quant(n, "addon", "addons")), "ok")

    def use_preset(name):
        """Aplica un modpack: quedan activos solo sus addons, no los demas."""
        hide_card()
        if not state["l4d2"]:
            notify("No se encontró L4D2.", "warn")
            return
        if state["_l4d2_was_running"] is True:
            notify("Cierre L4D2 antes de aplicar el modpack.", "warn")
            return
        saved = [str(i) for i in (state["presets"].get(name) or [])]
        found = [get_addon(i) for i in saved]
        missing = [i for i, addon in zip(saved, found) if not addon]
        installed = [addon for addon in found if addon]
        vscripts = [addon for addon in installed if addon.get("is_vscript")]
        compat = [addon for addon in installed if not addon.get("is_vscript")]
        if not compat:
            notify("El modpack no tiene addons instalados compatibles.", "warn")
            return
        target_ids = {addon["id"] for addon in compat}
        active = set(state["active_ids"])
        to_enable = [addon for addon in compat if addon["id"] not in active]
        to_disable = sorted(active - target_ids)

        def confirm_modpack():
            if state.get("_modpack_busy"):
                return
            state["_modpack_busy"] = True
            l4d2 = state["l4d2"]
            close_dlg(dlg)
            progress = show_progress(
                "Aplicando modpack...",
                "Dejando activos solo los addons de «%s»." % name)

            async def _run_modpack():
                error = None
                actual = None
                try:
                    if await asyncio.to_thread(core.l4d2_running):
                        raise RuntimeError("Cierre L4D2 antes de aplicar el modpack.")
                    await save_last_config_async(
                        "Antes de aplicar el modpack «%s»" % name, l4d2)
                    ok = await asyncio.to_thread(
                        core.apply_modpack, l4d2,
                        [dict(addon) for addon in compat], debug_log)
                    if not ok:
                        raise RuntimeError("No se pudo aplicar el modpack completo.")
                except Exception as ex:
                    error = str(ex)
                    dbg("modpack ERR %r" % ex)
                finally:
                    try:
                        actual = set(await asyncio.to_thread(core.currently_enabled, l4d2))
                    except Exception as ex:
                        error = error or str(ex)
                    state["_modpack_busy"] = False
                    close_progress(progress)
                if state["_closing"] or state["l4d2"] != l4d2:
                    return
                if actual is not None:
                    state["active_ids"] = actual
                complete = not error and actual is not None and target_ids <= actual
                if complete:
                    state["selected_ids"].difference_update(target_ids)
                refresh_list()
                if complete:
                    msg = "Modpack «%s» aplicado: %s." % (
                        name, _quant(len(target_ids), "addon activo", "addons activos"))
                    if missing:
                        msg += "  ·  %d no instalado(s)" % len(missing)
                    if vscripts:
                        msg += "  ·  %d VScript omitido(s)" % len(vscripts)
                    notify(msg, "ok")
                else:
                    notify("No se pudo aplicar el modpack por completo. %s" % (error or ""),
                           "warn" if actual is not None else "err")

            try:
                track_task(page.run_task(_run_modpack))
            except Exception as ex:
                state["_modpack_busy"] = False
                close_progress(progress)
                dbg("modpack task ERR %r" % ex)
                notify("No se pudo iniciar el modpack.", "err")

        items = [
            "Se dejarán activos solo los %s del modpack." % _quant(
                len(target_ids), "addon", "addons"),
            "Se activarán %d y se quitarán %d que no son del modpack." % (
                len(to_enable), len(to_disable)),
            "No se añaden dependencias ni otros mods automáticamente.",
        ]
        if missing:
            items.append("%d addon(s) del modpack ya no están instalados y se omitirán." %
                         len(missing))
        if vscripts:
            items.append("%d VScript(s) se omitirán: no funcionan con este método." %
                         len(vscripts))
        cnt = confirm_dialog_content(
            ft.Icons.SAVE_OUTLINED,
            "Aplicar modpack «%s»" % name,
            "Reemplaza los addons activos por los del modpack.",
            items,
            note=("No se borran VPKs de Workshop. Puedes volver atrás con "
                  "«Última config»."),
            width=500,
            color=ACCENT,
        )
        dlg = ft.AlertDialog(
            content=cnt,
            actions=[
                ft.TextButton("Cancelar",
                              on_click=lambda ev: close_dialog_anim(cnt)),
                ft.FilledButton(
                    "Aplicar modpack",
                    icon=ft.Icons.CHECK,
                    on_click=lambda ev: confirm_modpack(),
                    style=ft.ButtonStyle(
                        bgcolor=ACCENT, color=BG,
                        shape=ft.RoundedRectangleBorder(radius=8))),
            ],
            modal=True,
        )
        show_dlg(dlg)
        animate_display(cnt)

    def remove_preset(name):
        presets = dict(state["presets"])
        presets.pop(name, None)
        if not save_config_file("presets.json", presets):
            notify("No se pudo eliminar el preset guardado.", "err")
            return
        state["presets"] = presets
        hide_card()
        notify("Preset '%s' eliminado" % name, "ok")

    async def do_restore(e=None):
        if not state["l4d2"]:
            notify("No se encontró L4D2.", "warn")
            return
        if not await require_game_closed():
            return

        async def confirm_restore(e=None):
            if not await require_game_closed():
                return
            game, generation = state['l4d2'], state['_load_generation']
            close_dlg(dlg)
            progress = show_progress(
                "Restaurando original...",
                "Revirtiendo cambios del loader de forma segura.",
            )

            async def _run_restore():
                try:
                    await save_last_config_async("Antes de restaurar original", game)
                    ok = await asyncio.to_thread(
                        restore_all_changes, game, debug_log)
                except Exception as ex:
                    ok = False
                    dbg("restore async ERR %r" % ex)
                if state["_closing"]:
                    return
                close_progress(progress)
                if not await sync_active_state(game, generation):
                    return
                if not ok:
                    notify("No se pudo completar la restauración. No se tocaron "
                           "archivos ajenos; revise el registro de depuración.",
                           "err")
                    return
                state["selected_ids"].clear()
                state["preview_id"] = None
                set_pending_cleanup(set())
                sidebar_holder.content = build_sidebar()
                refresh_list()
                notify("L4D2 fue restaurado al estado anterior al loader.", "ok")

            try:
                track_task(page.run_task(_run_restore))
            except Exception as ex:
                dbg("restore task ERR %r" % ex)
                close_progress(progress)
                notify("No se pudo completar la restauración.", "err")

        cnt = confirm_dialog_content(
            ft.Icons.RESTORE,
            "Restaurar configuración original",
            "L4D2 volverá al estado previo a los cambios del loader.",
            [
                "Se restaurará gameinfo.txt desde el respaldo seguro.",
                "Se revertirá la visión de infectado modificada por el loader.",
                "Se retirará cualquier cfg de glows que dejara una versión anterior del loader.",
                "Se eliminarán únicamente copias de mods creadas por el loader.",
                "Se devolverán los vídeos originales del menú y se quitará el fondo personalizado.",
                "Se quitará el spray equipado.",
                "Se revertirán los cambios del loader en autoexec.cfg (mira, binds y spray).",
            ],
            note=("Los VPK de Workshop, mods externos y cambios ajenos al "
                  "programa se conservarán."),
            width=500,
            color=DANGER,
        )

        dlg = ft.AlertDialog(
            content=cnt,
            actions=[
                ft.TextButton("Cancelar",
                              on_click=lambda ev: close_dialog_anim(cnt)),
                ft.FilledButton(
                    "Restaurar original",
                    icon=ft.Icons.RESTORE,
                    on_click=confirm_restore,
                    style=ft.ButtonStyle(
                        bgcolor=DANGER, color=BG,
                        shape=ft.RoundedRectangleBorder(radius=8))),
            ],
            modal=True,
        )
        show_dlg(dlg)
        animate_display(cnt)

    header_layers = []
    if os.path.isfile(L4D2_BACKGROUND):
        header_layers.append(ft.Image(src=L4D2_BACKGROUND, width=1200,
                                      height=154, fit=ft.BoxFit.COVER,
                                      opacity=0.48))
    header_layers.extend([
        ft.Container(
            width=1200,
            height=154,
            gradient=ft.LinearGradient(
                begin=ft.Alignment(-1, 0),
                end=ft.Alignment(1, 0),
                colors=["#0C0F16F5", "#0C0F16C9", "#0C0F1680"],
            ),
        ),
        ft.Container(
            width=1200,
            height=154,
            gradient=ft.LinearGradient(
                begin=ft.Alignment(0, -1),
                end=ft.Alignment(0, 1),
                colors=["#0B101A18", "#080B12B8", "#070A10FA"],
            ),
        ),
        ft.Container(
            content=ft.Row(
                [
                    ft.Container(
                        content=ft.Column(
                            [
                                view_title,
                                ft.Row(
                                    [
                                        ft.Icon(getattr(ft.Icons, "SPORTS_ESPORTS",
                                                ft.Icons.INFO_OUTLINE),
                                                size=17, color=TEXT),
                                        ft.Text("Left 4 Dead 2", size=14,
                                                color=TEXT,
                                                weight=ft.FontWeight.W_700),
                                    ],
                                    spacing=7,
                                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                                ),
                                counts_text,
                            ],
                            spacing=6,
                        ),
                        padding=ft.Padding.only(left=0, right=18, top=4,
                                                bottom=6),
                        gradient=ft.LinearGradient(
                            begin=ft.Alignment(-1, 0),
                            end=ft.Alignment(1, 0),
                            colors=["#05070DCF", "#05070D72", "#05070D00"],
                        ),
                        border_radius=10,
                        expand=True,
                    ),
                    header_actions,
                ],
                vertical_alignment=ft.CrossAxisAlignment.END,
            ),
            padding=ft.Padding.only(left=22, right=22, top=22, bottom=18),
        ),
    ])

    header_row = ft.Container(
        content=ft.Stack(header_layers, height=154),
        height=154,
        border=ft.Border.only(bottom=ft.BorderSide(1, BORDER)),
        clip_behavior=ft.ClipBehavior.HARD_EDGE,
    )

    sort_group = ft.Container(
        content=ft.Row(
            [
                ft.Text("Ordenar", size=12, color=TEXT_DIM),
                sort_btn,
            ],
            spacing=6,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        ),
        bgcolor=SURFACE,
        border=ft.Border.all(1, BORDER),
        border_radius=10,
        padding=ft.Padding.only(left=10, right=4, top=2, bottom=2),
    )

    filters_row = ft.Row(
        [chips_row],
        spacing=8,
        vertical_alignment=ft.CrossAxisAlignment.CENTER,
    )

    list_toolbar = ft.Row(
        [sort_group, ft.Container(expand=True), desmar_btn],
        spacing=8,
        vertical_alignment=ft.CrossAxisAlignment.CENTER,
    )

    center_column = ft.Column(
        [
            header_row,
            pending_cleanup_banner,
            ft.Container(
                content=search_field,
                padding=ft.Padding.only(left=18, right=18, top=14),
            ),
            ft.Container(
                content=filters_row,
                padding=ft.Padding.only(left=18, right=18, top=8, bottom=10),
            ),
            ft.Container(
                content=list_toolbar,
                padding=ft.Padding.only(left=18, right=18, bottom=10),
            ),
            ft.Container(
                content=list_view,
                padding=ft.Padding.only(left=18, right=8, bottom=8),
                expand=True,
            ),
        ],
        spacing=0,
        expand=True,
    )

    detail_parts = l4d2_detail_panel.build_detail_panel(
        main_pane,
        on_open_workshop=open_steam,
        on_open_folder=open_folder,
        on_copy_id=copy_addon_id,
        on_toggle_fav=toggle_fav,
        get_current_addon=displayed_preview_addon,
    )
    workshop_button_ref[0] = detail_parts["workshop_button"]
    folder_button_ref[0] = detail_parts["folder_button"]
    copy_id_button_ref[0] = detail_parts["copy_id_button"]
    detail_status_ref[0] = detail_parts["status"]
    detail_fav_ref[0] = detail_parts["favorite"]
    preview_panel = detail_parts["panel"]

    center_wrap = ft.Container(
        content=ft.Row([center_column, preview_panel], expand=True,
                       spacing=12,
                       vertical_alignment=ft.CrossAxisAlignment.START),
        expand=True,
    )

    bottom_bar = ft.Container(
        content=ft.Row(
            [
                ft.Row(
                    [
                        ft.Container(
                            content=ft.Icon(ft.Icons.CHECK, size=13,
                                            color=BG),
                            width=19,
                            height=19,
                            bgcolor=ACCENT,
                            border_radius=10,
                            alignment=ft.Alignment.CENTER,
                        ),
                        footer_left_text,
                        ft.Container(width=12),
                        footer_selection_text,
                    ],
                    spacing=8,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
                ft.Container(expand=True),
                ft.Row([status_dot, status_text], spacing=7,
                       vertical_alignment=ft.CrossAxisAlignment.CENTER),
            ],
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        ),
        height=34,
        padding=ft.Padding.symmetric(horizontal=18, vertical=6),
        bgcolor="#0D1118",
        border=ft.Border.only(top=ft.BorderSide(1, BORDER)),
    )

    main_row = ft.Row(
        [
            sidebar_holder,
            ft.Container(
                content=ft.Column([center_wrap, bottom_bar], expand=True,
                                  spacing=0),
                padding=0, expand=True,
            ),
        ],
        expand=True, spacing=0,
    )

    def shutdown(e=None):
        if state["_closing"]:
            return
        state["_closing"] = True
        state["_load_generation"] += 1
        main_pane["generation"] += 1
        for future in list(state["_tasks"]):
            try:
                future.cancel()
            except Exception:
                pass
        state["_tasks"].clear()
        for dlg in list(dialogs.values()):
            close_dlg(dlg)
        modal_wrap.visible = False

    def apply_responsive_layout():
        width = float(getattr(page, "width", None) or DEFAULT_WINDOW_WIDTH)
        compact = width < 1000
        sidebar_holder.padding = 14 if compact else 18
        sidebar_holder.content.width = 172 if compact else 190
        preview_panel.width = 268 if compact else 286

    def resize_changed(e=None):
        pending = state.get("_resize_task")
        if pending:
            pending.cancel()

        async def _resize():
            try:
                await asyncio.sleep(0.08)
            except asyncio.CancelledError:
                return
            if not state["_closing"]:
                apply_responsive_layout()
                safe_update()

        try:
            state["_resize_task"] = track_task(page.run_task(_resize))
        except Exception:
            apply_responsive_layout()

    async def close_window():
        shutdown()
        try:
            await page.window.destroy()
        except Exception as ex:
            dbg("window destroy ERR %r" % ex)

    def window_event(e):
        if getattr(e, "type", None) == ft.WindowEventType.CLOSE:
            if state["_closing"]:
                return
            try:
                page.run_task(close_window)
            except Exception:
                shutdown()
        elif getattr(e, "type", None) in (
                ft.WindowEventType.RESIZE, ft.WindowEventType.RESIZED):
            resize_changed()

    page.on_resize = resize_changed
    try:
        page.window.on_event = window_event
    except Exception:
        pass

    header_actions.content = build_header_actions()
    page.add(ft.Stack([main_row, toast_wrapper, modal_wrap], expand=True))
    if startup_warning:
        notify(startup_warning, "warn")
    apply_responsive_layout()
    ui_later(0.05, lambda: (apply_responsive_layout(), safe_update()))
    load_addons()
    try:
        state["_watch_task"] = track_task(page.run_task(watch_workshop))
    except Exception as ex:
        dbg("watch task ERR %r" % ex)
    try:
        track_task(page.run_task(check_update, silent=True))
    except Exception as ex:
        dbg("update check task ERR %r" % ex)


if __name__ == "__main__":
    if not l4d2_updater.is_frozen():
        l4d2_updater.ensure_scripts_executable(l4d2_updater.app_root())
    if hasattr(ft, "run"):
        ft.run(main)
    else:
        ft.app(target=main)
