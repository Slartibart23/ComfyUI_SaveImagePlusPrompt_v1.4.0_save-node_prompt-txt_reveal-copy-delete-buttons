# ComfyUI_SaveImagePlusPrompt
#
# Eine eigenstaendige Save-Node, inspiriert von "LayerUtility: SaveImagePlus V2"
# aus https://github.com/chflame163/ComfyUI_LayerStyle_Advance (MIT-Lizenz).
# Zusatzfunktion: Der verwendete Textprompt wird als TXT-Datei mit exakt dem
# gleichen Dateinamen wie das Bild im gleichen Ordner gespeichert.
#
# v1.5.0: Startnummer und benannte Presets (Speicherordner + Dateiname).
# v1.2.1: Doppelt-Lade-Schutz fuer die HTTP-Routen.
# v1.2.0: "Kopie in Ordner"-Button. v1.1.0: "Im Explorer zeigen"-Button. Die Node merkt sich pro Node-Instanz den
# zuletzt gespeicherten Bildpfad; ein Klick auf den Button (siehe web/) ruft
# einen HTTP-Endpoint auf, der den Windows-Explorer mit markierter Datei
# oeffnet (macOS: Finder, Linux: Dateimanager des Systems).

import os
import re
import sys
import json
import datetime
import shutil
import subprocess
import numpy as np
from PIL import Image
from PIL.PngImagePlugin import PngInfo

import folder_paths

# Zuletzt gespeicherter Bildpfad je Node-ID (nur fuer die laufende Session).
# Der Explorer-Endpoint oeffnet ausschliesslich Pfade aus diesem Dict --
# das Frontend kann also keine beliebigen Pfade oeffnen lassen.
_LAST_SAVED = {}


def _replace_tokens(text: str, now: datetime.datetime) -> str:
    """Ersetzt %date und %time wie im Original-Plugin."""
    text = text.replace("%date", now.strftime("%Y-%m-%d"))
    text = text.replace("%time", now.strftime("%H-%M-%S"))
    return text


def _open_in_file_manager(path: str) -> None:
    """Oeffnet den System-Dateimanager mit markierter/angezeigter Datei."""
    path = os.path.normpath(path)
    if sys.platform == "win32":
        # explorer /select,"C:\pfad\datei.jpg" markiert die Datei im Ordner.
        # Hinweis: explorer liefert oft Exit-Code 1, das ist KEIN Fehler.
        subprocess.Popen(["explorer", "/select,", path])
    elif sys.platform == "darwin":
        subprocess.Popen(["open", "-R", path])
    else:
        subprocess.Popen(["xdg-open", os.path.dirname(path)])


class SaveImagePlusPrompt:

    def __init__(self):
        self.output_dir = folder_paths.get_output_directory()
        self.temp_dir = folder_paths.get_temp_directory()

    @classmethod
    def INPUT_TYPES(cls):
        return {
            "required": {
                "images": ("IMAGE", {"tooltip": "The images to save."}),
                "custom_path": ("STRING", {
                    "default": "",
                    "tooltip": "Output folder, on any drive. Empty = ComfyUI's default output folder."}),
                "filename_prefix": ("STRING", {
                    "default": "comfyui",
                    "tooltip": "Filename without number and extension, e.g. Landscape_AI_APImage"}),
                "timestamp": (["None", "second", "millisecond"], {
                    "tooltip": "Add date and time to the filename, down to the second or millisecond."}),
                "format": (["jpg", "png"], {"tooltip": "File format: jpg or png."}),
                "quality": ("INT", {
                    "default": 93, "min": 10, "max": 100, "step": 1,
                    "tooltip": "jpg: image quality. png: always lossless, higher values compress less (larger file)."}),
                "dpi": ("INT", {
                    "default": 72, "min": 72, "max": 1200, "step": 1,
                    "tooltip": "DPI value written into the file. Does not change the pixel size."}),
                "meta_data": ("BOOLEAN", {
                    "default": False,
                    "tooltip": "Embed the workflow in the image (png only)."}),
                "save_workflow_as_json": ("BOOLEAN", {
                    "default": True,
                    "tooltip": "Also save the workflow as a .json file next to the image."}),
                "preview": ("BOOLEAN", {
                    "default": True,
                    "tooltip": "Show the saved image in the node."}),
            },
            "optional": {
                "prompt_text": ("STRING", {
                    "forceInput": True,
                    "tooltip": "Prompt to save as a .txt file with the same name as the image."}),
                "start_number_enabled": ("BOOLEAN", {
                    "default": False,
                    "tooltip": "Use start_number. Off = continue numbering as usual."}),
                "start_number": ("INT", {
                    "default": 0, "min": 0, "max": 99999,
                    "tooltip": "Numbering starts at least here. Higher numbers already in the folder win. 0 = no minimum."}),
            },
            "hidden": {
                "prompt": "PROMPT",
                "extra_pnginfo": "EXTRA_PNGINFO",
                "unique_id": "UNIQUE_ID",
            },
        }

    RETURN_TYPES = ()
    FUNCTION = "save_image_plus_prompt"
    OUTPUT_NODE = True
    CATEGORY = "image"

    def save_image_plus_prompt(self, images, custom_path, filename_prefix, timestamp,
                               format, quality, dpi, meta_data, save_workflow_as_json,
                               preview, prompt_text="", start_number_enabled=False,
                               start_number=0, prompt=None, extra_pnginfo=None,
                               unique_id=None):
        now = datetime.datetime.now()

        # ------------------------------------------------------------------
        # Zielordner bestimmen
        # ------------------------------------------------------------------
        custom_path = _replace_tokens(custom_path.strip(), now)
        filename_prefix = _replace_tokens(filename_prefix.strip(), now)

        # Der Prefix darf Unterordner enthalten (z.B. "projekt/bild")
        sub_dir, base_name = os.path.split(filename_prefix)
        if base_name == "":
            base_name = "comfyui"

        if custom_path != "":
            output_dir = os.path.join(custom_path, sub_dir)
        else:
            output_dir = os.path.join(self.output_dir, sub_dir)
        os.makedirs(output_dir, exist_ok=True)

        # ------------------------------------------------------------------
        # Optionaler Zeitstempel im Dateinamen
        # ------------------------------------------------------------------
        if timestamp == "second":
            base_name = f'{base_name}_{now.strftime("%Y-%m-%d_%H-%M-%S")}'
        elif timestamp == "millisecond":
            base_name = f'{base_name}_{now.strftime("%Y-%m-%d_%H-%M-%S")}_{now.microsecond // 1000:03d}'

        results = []
        for image in images:
            # Tensor -> PIL-Bild
            img_array = 255.0 * image.cpu().numpy()
            img = Image.fromarray(np.clip(img_array, 0, 255).astype(np.uint8))

            # ------------------------------------------------------------------
            # Laufende Nummer bestimmen: Der Ordner wird nach vorhandenen
            # Dateien mit dem Muster "<praefix>_<nummer>.<endung>" durchsucht.
            # Die hoechste gefundene Nummer wird uebernommen und mit derselben
            # Stellenzahl weitergezaehlt (z.B. _00435 -> _00436).
            # TXT- und JSON-Dateien werden dabei ignoriert, damit fehlende
            # Begleitdateien die Bild-Nummerierung nicht durcheinanderbringen.
            # ------------------------------------------------------------------
            pattern = re.compile(
                re.escape(base_name) + r"_(\d+)\.(png|jpg|jpeg|webp)$",
                re.IGNORECASE,
            )
            max_counter = 0
            digits = None
            for existing in os.listdir(output_dir):
                m = pattern.match(existing)
                if m:
                    num = int(m.group(1))
                    if num >= max_counter:
                        max_counter = num
                        digits = len(m.group(1))
            if digits is None:
                digits = 5  # Standard-Stellenzahl, falls der Ordner noch leer ist

            counter = max_counter + 1
            if start_number_enabled:
                # ab Startnummer weiterzaehlen, hoehere vorhandene Nummern gewinnen
                counter = max(counter, int(start_number))
            while True:
                file_stem = f"{base_name}_{counter:0{digits}d}"
                image_file_name = os.path.join(output_dir, f"{file_stem}.{format}")
                if not os.path.exists(image_file_name):
                    break
                counter += 1

            # ------------------------------------------------------------------
            # Bild speichern
            # ------------------------------------------------------------------
            if format == "png":
                png_info = None
                if meta_data:
                    png_info = PngInfo()
                    if prompt is not None:
                        png_info.add_text("prompt", json.dumps(prompt))
                    if extra_pnginfo is not None:
                        for key in extra_pnginfo:
                            png_info.add_text(key, json.dumps(extra_pnginfo[key]))
                img.save(image_file_name, pnginfo=png_info,
                         compress_level=int((100 - quality) / 10), dpi=(dpi, dpi))
            else:
                if img.mode == "RGBA":
                    img = img.convert("RGB")
                img.save(image_file_name, quality=quality, dpi=(dpi, dpi))

            # NEU (v1.1.0): Pfad fuer den "Im Explorer zeigen"-Button merken.
            # Bei Batches gewinnt das zuletzt gespeicherte Bild.
            if unique_id is not None:
                _LAST_SAVED[str(unique_id)] = os.path.abspath(image_file_name)

            # ------------------------------------------------------------------
            # Prompt als TXT mit identischem Dateinamen speichern.
            # Es wird stur derselbe Name wie beim gerade gespeicherten Bild
            # verwendet - eine evtl. vorhandene TXT wird ueberschrieben.
            # ------------------------------------------------------------------
            if prompt_text is not None and str(prompt_text).strip() != "":
                txt_file_name = os.path.splitext(image_file_name)[0] + ".txt"
                with open(txt_file_name, "w", encoding="utf-8") as f:
                    f.write(str(prompt_text))

            # ------------------------------------------------------------------
            # Optional: Workflow als JSON daneben speichern
            # ------------------------------------------------------------------
            if save_workflow_as_json and extra_pnginfo is not None and "workflow" in extra_pnginfo:
                json_file_name = os.path.splitext(image_file_name)[0] + ".json"
                with open(json_file_name, "w", encoding="utf-8") as f:
                    json.dump(extra_pnginfo["workflow"], f, indent=2)

            # ------------------------------------------------------------------
            # Vorschau im ComfyUI-Fenster
            # ------------------------------------------------------------------
            if preview:
                try:
                    rel = os.path.relpath(image_file_name, self.output_dir)
                    if not rel.startswith(".."):
                        # Datei liegt im normalen Output-Ordner
                        results.append({
                            "filename": os.path.basename(image_file_name),
                            "subfolder": os.path.dirname(rel),
                            "type": "output",
                        })
                    else:
                        raise ValueError("outside output dir")
                except ValueError:
                    # Datei liegt ausserhalb -> Vorschau-Kopie in den Temp-Ordner
                    os.makedirs(self.temp_dir, exist_ok=True)
                    preview_name = f"sipp_{now.strftime('%H%M%S%f')}_{counter:04d}.png"
                    img.save(os.path.join(self.temp_dir, preview_name))
                    results.append({
                        "filename": preview_name,
                        "subfolder": "",
                        "type": "temp",
                    })

        return {"ui": {"images": results}}


def _copy_last(node_id: str, target_dir: str):
    """Kopiert das zuletzt gespeicherte Bild dieser Node-ID samt gleichnamiger
    .txt- (und .json-)Begleitdatei mit identischem Dateinamen in target_dir.
    Rueckgabe: (ok, meldung)."""
    path = _LAST_SAVED.get(str(node_id))
    if not path:
        return False, "No image saved yet - run the workflow first."
    if not os.path.isfile(path):
        return False, f"File no longer exists: {path}"
    target_dir = str(target_dir or "").strip()
    if target_dir == "":
        return False, "Please enter a target folder in 'copy_to_folder' first."
    try:
        os.makedirs(target_dir, exist_ok=True)
    except Exception as e:
        return False, f"Cannot create target folder: {e}"

    import shutil
    copied = []
    stem = os.path.splitext(path)[0]
    for src in [path, stem + ".txt", stem + ".json"]:
        if os.path.isfile(src):
            dst = os.path.join(target_dir, os.path.basename(src))
            shutil.copy2(src, dst)  # identischer Name; vorhandene Datei wird ersetzt
            copied.append(os.path.basename(src))
    return True, "Copied: " + ", ".join(copied) + " -> " + os.path.normpath(target_dir)


def _delete_last(node_id: str):
    """Loescht das zuletzt gespeicherte Bild dieser Node-ID samt gleichnamiger
    .txt- und .json-Begleitdatei (nur diese drei Dateien, keine Ordner).
    Rueckgabe: (ok, meldung)."""
    node_id = str(node_id)
    path = _LAST_SAVED.get(node_id)
    if not path:
        return False, "No image saved yet - run the workflow first."
    stem = os.path.splitext(path)[0]
    deleted, errors = [], []
    for src in [path, stem + ".txt", stem + ".json"]:
        if os.path.isfile(src):
            try:
                os.remove(src)
                deleted.append(os.path.basename(src))
            except Exception as e:
                errors.append(f"{os.path.basename(src)}: {e}")
    # Eintrag entfernen: Nach dem Loeschen gibt es kein "letztes Bild" mehr,
    # ein zweiter Klick soll eine klare Meldung statt Fehlern liefern.
    _LAST_SAVED.pop(node_id, None)
    if errors:
        return False, "Errors: " + "; ".join(errors)
    if not deleted:
        return False, "Files already gone: " + os.path.basename(path)
    return True, "Deleted: " + ", ".join(deleted)


# ----------------------------------------------------------------------
# Presets: Name -> {custom_path, filename_prefix}. Die Datei liegt im
# User-Ordner von ComfyUI, damit sie Updates des Node-Packs uebersteht.
# ----------------------------------------------------------------------
# Mitgeliefertes Beispiel. Gilt nur, solange noch keine Preset-Datei existiert,
# ein geloeschtes Beispiel kommt also nicht zurueck.
_DEFAULT_PRESETS = {
    "Landscape1": {"custom_path": "O:\\____Landscape",
                   "filename_prefix": "Landscape_AI_APImage"},
}


def _presets_file() -> str:
    return os.path.join(folder_paths.get_user_directory(),
                        "saveimageplusprompt_presets.json")


def _load_presets() -> dict:
    """Liest alle Presets. Eine defekte Datei loest einen Fehler aus, damit
    sie beim naechsten Speichern nicht stillschweigend ueberschrieben wird."""
    path = _presets_file()
    if not os.path.isfile(path):
        return dict(_DEFAULT_PRESETS)
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)
    if not isinstance(data, dict):
        raise ValueError(f"Invalid preset file: {path}")
    return data


def _write_presets(presets: dict) -> None:
    path = _presets_file()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(presets, f, indent=2, ensure_ascii=False)
    os.replace(tmp, path)


def _save_preset(name, custom_path, filename_prefix) -> dict:
    """Legt ein Preset an oder ueberschreibt ein gleichnamiges."""
    name = str(name or "").strip()
    if name == "":
        raise ValueError("Please enter a preset name.")
    presets = _load_presets()
    presets[name] = {"custom_path": str(custom_path or ""),
                     "filename_prefix": str(filename_prefix or "")}
    _write_presets(presets)
    return presets


def _delete_preset(name) -> dict:
    presets = _load_presets()
    if name not in presets:
        raise ValueError(f"Preset not found: {name}")
    del presets[name]
    _write_presets(presets)
    return presets


# ----------------------------------------------------------------------
# HTTP-Endpoint fuer den "Im Explorer zeigen"-Button (web/open_explorer.js).
# Oeffnet NUR Pfade, die diese Node in der laufenden Session selbst
# gespeichert hat (Lookup ueber die Node-ID) - keine freien Pfade.
# ----------------------------------------------------------------------
try:
    from server import PromptServer
    from aiohttp import web as _aioweb

    # Schutz gegen doppeltes Laden des Moduls (z.B. Ordner-Duplikat in
    # custom_nodes oder lose .py-Kopie): Die Routen duerfen nur EINMAL
    # registriert werden, sonst crasht ComfyUI beim Start mit
    # "method POST is already registered". Das Flag liegt bewusst auf der
    # geteilten PromptServer-Instanz, nicht im Modul.
    if getattr(PromptServer.instance, "_sipp_routes_registered", False):
        raise RuntimeError(
            "SaveImagePlusPrompt-Routen bereits registriert - zweite Kopie des "
            "Node-Packs erkannt (custom_nodes auf Duplikate pruefen). "
            "Routen-Registrierung wird uebersprungen, Node funktioniert weiter.")
    PromptServer.instance._sipp_routes_registered = True

    @PromptServer.instance.routes.post("/saveimageplusprompt/open_explorer")
    async def _sipp_open_explorer(request):
        try:
            data = await request.json()
        except Exception:
            data = {}
        node_id = str(data.get("node_id", ""))
        path = _LAST_SAVED.get(node_id)
        if not path:
            return _aioweb.json_response(
                {"ok": False,
                 "error": "No image saved yet - run the workflow first."})
        if not os.path.isfile(path):
            return _aioweb.json_response(
                {"ok": False,
                 "error": f"File no longer exists: {path}"})
        try:
            _open_in_file_manager(path)
            return _aioweb.json_response({"ok": True, "path": path})
        except Exception as e:
            return _aioweb.json_response({"ok": False, "error": str(e)})

    @PromptServer.instance.routes.post("/saveimageplusprompt/copy_last")
    async def _sipp_copy_last(request):
        try:
            data = await request.json()
        except Exception:
            data = {}
        ok, msg = _copy_last(str(data.get("node_id", "")),
                             data.get("target_dir", ""))
        key = "message" if ok else "error"
        return _aioweb.json_response({"ok": ok, key: msg})

    @PromptServer.instance.routes.post("/saveimageplusprompt/delete_last")
    async def _sipp_delete_last(request):
        try:
            data = await request.json()
        except Exception:
            data = {}
        ok, msg = _delete_last(str(data.get("node_id", "")))
        key = "message" if ok else "error"
        return _aioweb.json_response({"ok": ok, key: msg})

    @PromptServer.instance.routes.get("/saveimageplusprompt/presets")
    async def _sipp_get_presets(request):
        try:
            return _aioweb.json_response({"ok": True, "presets": _load_presets()})
        except Exception as e:
            return _aioweb.json_response({"ok": False, "error": str(e)})

    @PromptServer.instance.routes.post("/saveimageplusprompt/save_preset")
    async def _sipp_save_preset(request):
        try:
            data = await request.json()
            presets = _save_preset(data.get("name"), data.get("custom_path"),
                                   data.get("filename_prefix"))
            return _aioweb.json_response({"ok": True, "presets": presets})
        except Exception as e:
            return _aioweb.json_response({"ok": False, "error": str(e)})

    @PromptServer.instance.routes.post("/saveimageplusprompt/delete_preset")
    async def _sipp_delete_preset(request):
        try:
            data = await request.json()
            presets = _delete_preset(data.get("name"))
            return _aioweb.json_response({"ok": True, "presets": presets})
        except Exception as e:
            return _aioweb.json_response({"ok": False, "error": str(e)})

except Exception as _e:
    # Ausserhalb einer laufenden ComfyUI-Instanz (z.B. Tests) einfach ohne Route weiter.
    print(f"[SaveImagePlusPrompt] Explorer-Route nicht registriert: {_e}")


NODE_CLASS_MAPPINGS = {
    "SaveImagePlusPrompt": SaveImagePlusPrompt,
}

NODE_DISPLAY_NAME_MAPPINGS = {
    "SaveImagePlusPrompt": "Save Image + Prompt TXT (Copy & Reveal)",
}
