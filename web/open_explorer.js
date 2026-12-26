// SaveImagePlusPrompt - Frontend-Erweiterung (v1.5.0)
// Button 1: "Im Explorer zeigen"  -> oeffnet den Dateimanager mit der zuletzt
//           gespeicherten Bilddatei.
// Feld:     "copy_to_folder"      -> Zielordner fuer die Kopie. Der Wert wird
//           in node.properties gespeichert (nicht in widgets_values), damit
//           alte Workflows sauber laden und der Pfad trotzdem im
//           Workflow-JSON erhalten bleibt.
// Button 2: "Kopie in Ordner speichern" -> kopiert das zuletzt gespeicherte
//           Bild samt gleichnamiger .txt (und .json) mit identischem
//           Dateinamen in den Zielordner. Reine Dateikopie, keine
//           Neugenerierung.
// Presets:  stehen ganz oben. Sie sind reine Oberflaeche (serialize: false)
//           und verschieben die gespeicherten Feldwerte alter Workflows nicht.

import { app } from "../../scripts/app.js";
import { api } from "../../scripts/api.js";

const NO_PRESET = "(none)";
const presetStore = { items: {}, widgets: new Set() };
const presetNames = () => [
    NO_PRESET,
    ...Object.keys(presetStore.items).sort((a, b) => a.localeCompare(b)),
];

app.registerExtension({
    name: "SaveImagePlusPrompt.OpenExplorer",

    beforeRegisterNodeDef(nodeType, nodeData) {
        if (nodeData.name !== "SaveImagePlusPrompt") return;

        const origOnNodeCreated = nodeType.prototype.onNodeCreated;
        nodeType.prototype.onNodeCreated = function () {
            origOnNodeCreated?.apply(this, arguments);

            const node = this;
            node.properties = node.properties || {};

            const noSerialize = (w) => {
                w.serialize = false;
                w.options = Object.assign({}, w.options, { serialize: false });
            };

            const showToast = (ok, msg) => {
                if (app.extensionManager?.toast?.add) {
                    app.extensionManager.toast.add({
                        severity: ok ? "success" : "warn",
                        summary: "Save Image Plus",
                        detail: msg,
                        life: 4000,
                    });
                } else if (!ok) {
                    alert("Save Image Plus: " + msg);
                }
            };

            const post = async (route, body) => {
                const resp = await api.fetchApi(route, {
                    method: "POST",
                    headers: { "Content-Type": "application/json" },
                    body: JSON.stringify(body),
                });
                return await resp.json();
            };

            // ---------------- Button: Im Explorer zeigen ----------------
            const explorerW = this.addWidget(
                "button",
                "\uD83D\uDCC2 Reveal in file manager",
                null,
                async () => {
                    try {
                        const data = await post(
                            "/saveimageplusprompt/open_explorer",
                            { node_id: String(node.id) }
                        );
                        if (!data.ok) {
                            showToast(false, data.error || "Unknown error");
                        }
                    } catch (err) {
                        console.error("[SaveImagePlusPrompt] open_explorer failed:", err);
                        alert("Save Image Plus: request failed - " + err);
                    }
                }
            );
            noSerialize(explorerW);

            // ---------------- Feld: Zielordner fuer Kopie ----------------
            const folderW = this.addWidget(
                "text",
                "copy_to_folder",
                node.properties.copy_target ?? "",
                (v) => { node.properties.copy_target = v; }
            );
            noSerialize(folderW);

            // ---------------- Button: Kopie in Ordner speichern ----------------
            const copyW = this.addWidget(
                "button",
                "\uD83D\uDCBE Save Training File",
                null,
                async () => {
                    try {
                        const data = await post(
                            "/saveimageplusprompt/copy_last",
                            {
                                node_id: String(node.id),
                                target_dir: folderW.value ?? "",
                            }
                        );
                        showToast(
                            data.ok,
                            data.ok
                                ? (data.message || "Copied.")
                                : (data.error || "Unknown error")
                        );
                    } catch (err) {
                        console.error("[SaveImagePlusPrompt] copy_last failed:", err);
                        alert("Save Image Plus: request failed - " + err);
                    }
                }
            );
            noSerialize(copyW);

            // ---------------- Button: Delete Last Generated Image ----------------
            // Loescht das zuletzt gespeicherte Bild samt .txt/.json aus dem
            // Original-Speicherordner. Mit Rueckfrage gegen Fehlklicks.
            const deleteW = this.addWidget(
                "button",
                "\uD83D\uDDD1\uFE0F Delete Last Generated Image",
                null,
                async () => {
                    if (!confirm("Delete the last generated image together with its .txt/.json files?")) {
                        return;
                    }
                    try {
                        const data = await post(
                            "/saveimageplusprompt/delete_last",
                            { node_id: String(node.id) }
                        );
                        showToast(
                            data.ok,
                            data.ok
                                ? (data.message || "Deleted.")
                                : (data.error || "Unknown error")
                        );
                    } catch (err) {
                        console.error("[SaveImagePlusPrompt] delete_last failed:", err);
                        alert("Save Image Plus: request failed - " + err);
                    }
                }
            );
            noSerialize(deleteW);

            // ---------------- Presets: Speicherordner + Dateiname ----------------
            // Auswahl traegt die Werte in custom_path und filename_prefix ein.
            // Gespeichert wird serverseitig, die Presets gelten fuer alle Workflows.
            const presetW = this.addWidget(
                "combo",
                "preset",
                NO_PRESET,
                (v) => {
                    node.properties.preset = v;
                    const p = presetStore.items[v];
                    if (!p) return;
                    for (const key of ["custom_path", "filename_prefix"]) {
                        const w = node.widgets.find((x) => x.name === key);
                        if (w) w.value = p[key] ?? "";
                    }
                    node.setDirtyCanvas?.(true, true);
                },
                { values: presetNames() }
            );
            noSerialize(presetW);

            const usePresets = (items, selected) => {
                presetStore.items = items;
                // Alle Save-Nodes im Graphen nutzen dieselbe Liste
                presetStore.widgets.forEach((w) => {
                    w.options.values = presetNames();
                    if (!Object.hasOwn(items, w.value)) w.value = NO_PRESET;
                });
                if (selected !== undefined) node.properties.preset = selected;
                node.syncPreset();
                node.setDirtyCanvas?.(true, true);
            };

            // Zuletzt gewaehltes Preset anzeigen (ohne die Felder zu aendern)
            node.syncPreset = () => {
                const name = node.properties?.preset;
                presetW.value = Object.hasOwn(presetStore.items, name ?? "")
                    ? name : NO_PRESET;
            };

            presetStore.widgets.add(presetW);
            const origOnRemoved = node.onRemoved;
            node.onRemoved = function () {
                presetStore.widgets.delete(presetW);
                return origOnRemoved?.apply(this, arguments);
            };

            api.fetchApi("/saveimageplusprompt/presets")
                .then((r) => r.json())
                .then((data) => {
                    if (data.ok) usePresets(data.presets);
                    else showToast(false, data.error || "Could not load presets");
                })
                .catch((err) =>
                    console.error("[SaveImagePlusPrompt] presets failed:", err));

            const savePresetW = this.addWidget(
                "button",
                "\u2B50 Save Preset",
                null,
                async () => {
                    const current = presetW.value === NO_PRESET ? "" : presetW.value;
                    const message = "Preset name (an existing name is updated):";
                    // ComfyUI Desktop kennt window.prompt nicht
                    const dialog = app.extensionManager?.dialog;
                    const name = (dialog?.prompt
                        ? await dialog.prompt({
                            title: "Save Preset", message, defaultValue: current })
                        : prompt(message, current))?.trim();
                    if (!name) return;
                    if (name === NO_PRESET) {
                        showToast(false, "This name is reserved.");
                        return;
                    }
                    if (name !== current && Object.hasOwn(presetStore.items, name)
                        && !confirm(`Overwrite preset "${name}"?`)) {
                        return;
                    }
                    const val = (key) =>
                        node.widgets.find((x) => x.name === key)?.value ?? "";
                    try {
                        const data = await post("/saveimageplusprompt/save_preset", {
                            name,
                            custom_path: val("custom_path"),
                            filename_prefix: val("filename_prefix"),
                        });
                        if (data.ok) usePresets(data.presets, name);
                        showToast(data.ok, data.ok
                            ? `Preset saved: ${name}`
                            : (data.error || "Unknown error"));
                    } catch (err) {
                        console.error("[SaveImagePlusPrompt] save_preset failed:", err);
                        alert("Save Image Plus: request failed - " + err);
                    }
                }
            );
            noSerialize(savePresetW);

            const deletePresetW = this.addWidget(
                "button",
                "\u2716 Delete Preset",
                null,
                async () => {
                    const name = presetW.value;
                    if (name === NO_PRESET) {
                        showToast(false, "Select a preset first.");
                        return;
                    }
                    if (!confirm(`Delete preset "${name}"? Saved images are not affected.`)) {
                        return;
                    }
                    try {
                        const data = await post(
                            "/saveimageplusprompt/delete_preset", { name });
                        if (data.ok) usePresets(data.presets);
                        showToast(data.ok, data.ok
                            ? `Preset deleted: ${name}`
                            : (data.error || "Unknown error"));
                    } catch (err) {
                        console.error("[SaveImagePlusPrompt] delete_preset failed:", err);
                        alert("Save Image Plus: request failed - " + err);
                    }
                }
            );
            noSerialize(deletePresetW);

            // Presets ganz nach oben, ueber custom_path
            const presetWidgets = [presetW, savePresetW, deletePresetW];
            const others = this.widgets.filter((w) => !presetWidgets.includes(w));
            this.widgets.splice(0, this.widgets.length, ...presetWidgets, ...others);

            presetW.tooltip = "Pick a preset to fill in custom_path and filename_prefix. You can still edit both afterwards.";
            savePresetW.tooltip = "Save the current folder and filename under a name. An existing name is updated.";
            deletePresetW.tooltip = "Delete the selected preset after a confirmation. Saved images are not affected.";
            explorerW.tooltip = "Open the file manager with the last saved image selected.";
            folderW.tooltip = "Target folder for Save Training File.";
            copyW.tooltip = "Copy the last image with its .txt and .json to copy_to_folder. Files with the same name are replaced.";
            deleteW.tooltip = "Delete the last image with its .txt and .json after a confirmation.";
        };

        // Beim Laden eines Workflows den gespeicherten Zielordner ins Feld holen
        const origOnConfigure = nodeType.prototype.onConfigure;
        nodeType.prototype.onConfigure = function () {
            origOnConfigure?.apply(this, arguments);
            const folderW = this.widgets?.find((x) => x.name === "copy_to_folder");
            if (folderW && this.properties?.copy_target !== undefined) {
                folderW.value = this.properties.copy_target;
            }
            this.syncPreset?.();
        };
    },
});
