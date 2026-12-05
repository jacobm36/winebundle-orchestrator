"use strict";
// Boomrunner: copies just the data files of Doom, Quake, Quake II/III and Duke Nukem 3D and,
// if the user wants, adds them to the library to play with an engine that is already
// installed. Shares helpers with local.js.
const BOOM_ENGINES = {
  doom: "UZDoom or GZDoom", quake: "Ironwail, vkQuake or QuakeSpasm",
  quake2: "Yamagi Quake II", quake3: "ioquake3 or Quake3e", duke3d: "EDuke32"
};
const FILE_STATES = {new: "Will be copied", same: "Already there", different: "Differs from your copy"};
const boom = {scan: null, game: null, busy: false};

pickerFields.boomSource = () => ({
  title: "Choose the game",
  filter: "Select an installer, disc image or data file (.exe, .iso, .zip, .wad, .pak, .pk3, .grp), " +
    "or open a game folder, such as a Steam game's folder, and select Choose.",
  kind: "boom", either: true, input: el("boom-source"),
  starts: [parentOf(el("boom-source").value), remembered("boom"), place("Downloads")]
});

function boomStatus(text, failed = false) {
  el("boom-scan-status").textContent = text;
  el("boom-scan-status").classList.toggle("error", failed);
}
function boomRender() {
  const scanning = boom.busy;
  el("boom-scan").disabled = scanning || !connected || !el("boom-source").value.trim();
  el("boom-back").disabled = scanning;
  const ready = boom.scan && boomChoices();
  el("boom-add-games").disabled = scanning || !ready || !ready.titles.length ||
    ready.titles.some(id => boom.scan.titles.find(item => item.id === id).missing.length);
  const playing = Boolean(ready && ready.titles.some(id =>
    ready.engines[boom.scan.titles.find(item => item.id === id).family]));
  el("boom-add-games").textContent = playing ? "Copy files and add to library" : "Copy files";
  el("boom-shortcuts").hidden = !playing;
  el("boom-cancel").disabled = scanning;
}

function openBoom() {
  current = "";
  state = null;
  boom.game = null;
  discardScan();
  showView("boom");
  el("boom-title").textContent = "Add Doom, Quake or Duke Nukem 3D";
  el("boom-add").hidden = false;
  el("boom-found").hidden = true;
  el("boom-game").hidden = true;
  el("boom-source").value = "";
  boomStatus("");
  message("");
  boomRender();
  el("boom-title").focus();
}
function discardScan() {
  if (boom.scan) api("/api/boom/discard", {scan: boom.scan.scan}).catch(() => {});
  boom.scan = null;
}

async function boomScan() {
  const source = el("boom-source").value.trim();
  if (!source) return;
  discardScan();
  boom.busy = true;
  el("boom-found").hidden = true;
  boomStatus(/\.(exe|iso|zip|7z|rar|cab)$/i.test(source) ?
    "Unpacking and looking for game files. Large installers can take a few minutes..." :
    "Looking for game files...");
  boomRender();
  try {
    boom.scan = await api("/api/boom/scan", {source});
    const count = boom.scan.titles.length;
    boomStatus(`Found ${count} game${count === 1 ? "" : "s"}. Check the choices below, then copy the files.`);
    showFound();
  } catch (exc) {
    boomStatus(exc.message, true);
  } finally {
    boom.busy = false;
    boomRender();
  }
}

function boomChoices() {
  if (!boom.scan) return null;
  const folders = {}, engines = {};
  el("boom-families").querySelectorAll("[data-family-folder]").forEach(input => {
    folders[input.dataset.familyFolder] = input.value.trim();
  });
  el("boom-families").querySelectorAll("[data-family-engine]").forEach(select => {
    const play = el("boom-families").querySelector(`[data-family-play="${select.dataset.familyEngine}"]`);
    if (select.value && play.checked) engines[select.dataset.familyEngine] = select.value;
  });
  const titles = Array.from(el("boom-families").querySelectorAll("[data-title]:checked"))
    .map(box => box.dataset.title);
  return {folders, engines, titles};
}

function showFound(previous = null) {
  const scan = boom.scan;
  el("boom-found").hidden = false;
  el("boom-families").replaceChildren(...scan.families.map(family => {
    const group = document.createElement("fieldset");
    group.className = "option-group boom-family";
    const legend = document.createElement("legend");
    legend.textContent = family.name;
    group.append(legend);
    for (const title of scan.titles.filter(item => item.family === family.id)) {
      const label = document.createElement("label");
      label.className = "check";
      const box = document.createElement("input");
      box.type = "checkbox";
      box.dataset.title = title.id;
      box.checked = previous ? previous.titles.includes(title.id) : !title.missing.length;
      box.disabled = Boolean(title.missing.length);
      box.addEventListener("change", boomRender);
      label.append(box, ` ${title.name}`);
      group.append(label);
      const note = title.missing.length ?
        `Needs ${title.missing.join(", ")} in the game folder. Add the base game first, or choose the folder that has it.` :
        title.warning;
      if (note) {
        const detail = document.createElement("p");
        detail.className = title.missing.length ? "field-status error" : "field-status";
        detail.textContent = note;
        group.append(detail);
      }
    }
    const field = document.createElement("div");
    field.className = "field";
    const id = `boom-folder-${family.id}`;
    const caption = document.createElement("label");
    caption.htmlFor = id;
    caption.textContent = "Game folder";
    const row = document.createElement("div");
    row.className = "path-row";
    const input = document.createElement("input");
    input.id = id;
    input.dataset.familyFolder = family.id;
    input.value = family.folder;
    input.addEventListener("change", redescribe);
    const browse = document.createElement("button");
    browse.type = "button";
    browse.className = "secondary";
    browse.textContent = "Browse...";
    browse.setAttribute("aria-label", `Browse for the ${family.name} folder`);
    pickerFields[id] = () => ({
      title: `Choose the ${family.name} folder`, kind: "folder", input,
      filter: `${family.help} Open the folder, then select Use this folder.`,
      starts: [input.value, parentOf(input.value), place("Games"), place("Home")]
    });
    browse.addEventListener("click", () => openPicker(id));
    const help = document.createElement("p");
    help.className = "muted";
    help.textContent = `${family.help} Files you already have there are kept.`;
    row.append(input, browse);
    field.append(caption, row, help);
    group.append(field);
    const play = document.createElement("label");
    play.className = "check";
    const playBox = document.createElement("input");
    playBox.type = "checkbox";
    playBox.dataset.familyPlay = family.id;
    playBox.disabled = !family.engines.length;
    playBox.checked = family.engines.length > 0 &&
      (previous ? Boolean(previous.engines[family.id]) : true);
    playBox.addEventListener("change", boomRender);
    play.append(playBox, " Add to my library to play");
    group.append(play);
    if (family.engines.length) {
      const engine = document.createElement("label");
      engine.className = "boom-engine-choice";
      engine.textContent = "Play with";
      const select = document.createElement("select");
      select.dataset.familyEngine = family.id;
      select.replaceChildren(...family.engines.map(option => new Option(option.name, option.id)));
      if (previous && previous.engines[family.id]) select.value = previous.engines[family.id];
      select.addEventListener("change", boomRender);
      playBox.addEventListener("change", () => { select.disabled = !playBox.checked; });
      select.disabled = !playBox.checked;
      engine.append(select);
      group.append(engine);
    } else {
      const none = document.createElement("p");
      none.className = "field-status";
      none.textContent = `No ${family.name} engine was found, so the files will only be copied. ` +
        `To play them later, install ${BOOM_ENGINES[family.id]}, then add the game folder here again.`;
      group.append(none);
    }
    const files = document.createElement("details");
    const summary = document.createElement("summary");
    const copying = family.files.filter(file => file.state === "new").length;
    summary.textContent = `${family.files.length} file${family.files.length === 1 ? "" : "s"}` +
      (copying ? `, ${copying} to copy` : ", all already in place");
    const list = document.createElement("ul");
    list.className = "boom-files";
    list.append(...family.files.map(file => {
      const item = document.createElement("li");
      item.textContent = `${file.name}: ${FILE_STATES[file.state]}${file.label ? ` (${file.label})` : ""}`;
      if (file.state === "different") item.className = "error";
      return item;
    }));
    files.append(summary, list);
    files.open = family.files.some(file => file.state === "different");
    group.append(files);
    return group;
  }));
  const conflicts = scan.families.some(family => family.files.some(file => file.state === "different"));
  el("boom-replace-field").hidden = !conflicts;
  if (!conflicts) el("boom-replace").checked = false;
  el("boom-desktop").disabled = !scan.desktopFolder;
  if (!scan.desktopFolder) el("boom-desktop").checked = false;
  boomRender();
}

async function redescribe() {
  const choices = boomChoices();
  if (Object.values(choices.folders).some(folder => !folder.startsWith("/"))) {
    boomStatus("Game folders must be full paths, starting with /.", true);
    return;
  }
  boom.busy = true;
  boomRender();
  try {
    boom.scan = await api("/api/boom/describe", {scan: boom.scan.scan, folders: choices.folders});
    boomStatus("Updated for the folders you chose.");
    showFound(choices);
  } catch (exc) {
    boomStatus(exc.message, true);
  } finally {
    boom.busy = false;
    boomRender();
  }
}

async function boomAdd() {
  const choices = boomChoices();
  boom.busy = true;
  boomRender();
  boomStatus("Copying game files...");
  try {
    const result = await api("/api/boom/add", {
      scan: boom.scan.scan, ...choices, replace: el("boom-replace").checked,
      menu: el("boom-menu").checked, desktop: el("boom-desktop").checked});
    const name = id => el("boom-families").querySelector(`[data-title="${id}"]`).parentElement.textContent.trim();
    const listed = choices.titles.filter(id => choices.engines[boom.scan.titles.find(item => item.id === id).family]);
    const copiedOnly = choices.titles.filter(id => !listed.includes(id));
    const files = result.copied.length ?
      `Copied ${result.copied.length} file${result.copied.length === 1 ? "" : "s"} to ${Object.values(result.folders).join(" and ")}.` :
      `The files were already in ${Object.values(result.folders).join(" and ")}.`;
    const kept = result.kept.length ?
      ` Kept your own ${result.kept.length === 1 ? "copy" : "copies"} of ${result.kept.map(path => path.split("/").pop()).join(", ")}.` : "";
    const parts = [files + kept];
    if (listed.length) parts.push(`Added ${listed.map(name).join(", ")} to your library.`);
    if (copiedOnly.length && listed.length) parts.push(`${copiedOnly.map(name).join(", ")}: files only.`);
    boom.scan = null;
    home();
    message(parts.join(" "));
  } catch (exc) {
    boomStatus(exc.message, true);
  } finally {
    boom.busy = false;
    boomRender();
  }
}

async function openBoomGame(id) {
  current = "";
  state = null;
  discardScan();
  showView("boom");
  el("boom-add").hidden = true;
  el("boom-found").hidden = true;
  el("boom-game").hidden = false;
  el("boom-remove-confirm").hidden = true;
  message("");
  try {
    boom.game = await api(`/api/boom/${id}`);
  } catch (exc) { error(exc); return; }
  showBoomGame();
  el("boom-title").focus();
}
function showBoomGame() {
  const game = boom.game;
  el("boom-title").textContent = game.name;
  el("boom-game-status").textContent = boomStatusText(game);
  el("boom-game-status").classList.toggle("error", Boolean(game.missing.length));
  el("boom-play").disabled = Boolean(game.missing.length);
  el("boom-game-folder").textContent = game.root;
  const select = el("boom-engine");
  select.replaceChildren(...game.engines.map(option => new Option(option.name, option.id)));
  if (!game.engines.some(option => option.id === game.engine)) {
    select.add(new Option(`${game.engineName} (not found)`, game.engine));
  }
  select.value = game.engine;
  el("boom-game-menu").checked = game.shortcuts.menu;
  el("boom-game-desktop").checked = game.shortcuts.desktop;
  el("boom-game-desktop").disabled = !game.shortcuts.desktopFolder;
}
function boomStatusText(game) {
  return game.missing.length ? `Missing ${game.missing.join(", ")} in ${game.root}` :
    `Ready to play with ${game.engineName}`;
}
async function boomAction(action, body, done) {
  try {
    const result = await api(`/api/boom/${boom.game.id}/${action}`, body);
    if (done) done(result);
  } catch (exc) {
    error(exc);
  }
}
async function playBoom(id) {
  try {
    await api(`/api/boom/${id}/play`, {});
    message("Game started. It opens in its own window.");
  } catch (exc) { error(exc); }
}

el("boom-source").addEventListener("input", boomRender);
el("boom-source").addEventListener("keydown", event => {
  if (event.key === "Enter") boomScan();
});
el("boom-scan").addEventListener("click", boomScan);
el("boom-add-games").addEventListener("click", boomAdd);
el("boom-cancel").addEventListener("click", () => { discardScan(); home(); });
el("boom-back").addEventListener("click", () => { discardScan(); home(); });
el("boom-play").addEventListener("click", () => playBoom(boom.game.id));
el("boom-engine").addEventListener("change", () => boomAction(
  "engine", {engine: el("boom-engine").value}, result => {
    boom.game = {...boom.game, ...result};
    showBoomGame();
    message(`${boom.game.name} now plays with ${boom.game.engineName}.`);
  }));
for (const id of ["boom-game-menu", "boom-game-desktop"]) {
  el(id).addEventListener("change", () => boomAction("shortcuts", {
    menu: el("boom-game-menu").checked, desktop: el("boom-game-desktop").checked}, result => {
    boom.game.shortcuts = result;
    showBoomGame();
    message("Shortcuts updated.");
  }));
}
el("boom-remove").addEventListener("click", () => {
  el("boom-remove-text").textContent = `${boom.game.name} and its shortcuts will be removed from your library. ` +
    `Its game files stay in ${boom.game.root}, because other games and mods may use them.`;
  el("boom-remove-confirm").hidden = false;
  el("boom-remove-no").focus();
});
el("boom-remove-no").addEventListener("click", () => { el("boom-remove-confirm").hidden = true; });
el("boom-remove-yes").addEventListener("click", () => boomAction("remove", {}, () => {
  const name = boom.game.name;
  home();
  message(`Removed ${name} from your library. Its game files were kept.`);
}));
el("add-boom").addEventListener("click", openBoom);
el("welcome-boom").addEventListener("click", openBoom);
