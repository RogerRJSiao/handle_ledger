"use strict";
const $ = (id) => document.getElementById(id);
const el = (tag, props = {}, ...children) => {
  const node = Object.assign(document.createElement(tag), props);
  node.append(...children);
  return node;
};
let options, draftId = null, saveTimer, idleTimer, saving = Promise.resolve(), dirty = false;

// ---- 連線 ----
async function api(path, body) {
  let response;
  try {
    response = await fetch("/api/" + path, body === undefined ? { headers: { "ngrok-skip-browser-warning": "1" } } : {
      method: "POST", headers: { "Content-Type": "application/json", "X-Ledger": "1" }, body: JSON.stringify(body),
    });
  } catch { throw new Error("連不到系統,請確認程式仍在執行"); }
  let data;
  try { data = await response.json(); } catch { throw new Error("連不到系統,請確認電腦上的程式和 ngrok 仍在執行"); } // ngrok 的錯誤頁不是 JSON
  if (response.status === 401 && path !== "login") showLogin(data.error);
  if (!response.ok) throw Object.assign(new Error(data.error), { data, status: response.status });
  if (options && path !== "session") watchIdle();
  return data;
}
function watchIdle() {
  clearTimeout(idleTimer);
  idleTimer = setTimeout(() => api("session").catch(() => {}), options.idle_seconds * 1000 + 1000);
}
function notify(text, bad = false) { // bad:錯誤警示,用紅色;其他通知用綠色
  $("notice").textContent = text; $("notice").hidden = !text; $("notice").classList.toggle("bad", bad);
}
const warn = (error) => notify(error.message, true);

// ---- 登入 ----
function showLogin(message = "") {
  clearTimeout(idleTimer); clearTimeout(saveTimer); stopVoice();
  document.querySelectorAll("dialog[open]").forEach((d) => d.close());
  $("main").hidden = true; $("login").hidden = false; document.title = "家庭記帳平台";
  topStores = []; $("search").reset(); $("months").replaceChildren(); markRange("0"); keepAllStates(); $("records").replaceChildren(); $("count").textContent = ""; // 下一位登入者的範圍可能不同
  resetAudit();
  $("login-error").textContent = message;
}
async function start() {
  try { options = await api("session"); } catch (error) { return showLogin(error.message); }
  const canRead = options.scopes.read, canAdd = options.scopes.add.length > 0;
  $("login").hidden = true; $("main").hidden = false;
  $("who").textContent = `使用者：${options.user}`; $("rights").replaceChildren(rightsTable()); showRights(false);
  pickedAccounts = []; showAccounts();
  $("tab-new").hidden = !canAdd; $("tab-records").hidden = !canRead.length;
  $("mode").hidden = options.backend !== "local";
  $("switch").hidden = !options.approve.length;
  watchIdle(); newDraft(); activeTab = canAdd ? "new" : "records"; showMode(false);
  if (canAdd) { loadTopStores(); await listDrafts(); }
  else if (canRead.length) await loadRecords().catch(warn);
  else notify("這個帳號沒有任何帳別的權限,請聯絡管理者", true);
}

// ---- 頁首:點名字才展開權限表格 ----
function rightsTable() {
  const { read: canRead, add, mod, del } = options.scopes, own = canRead.length > 0;  // 看不到的資料,本人也不能改
  const mark = (yes) => el("td", { textContent: yes ? "✓" : "–", className: yes ? "yes" : "no", ariaLabel: yes ? "可以" : "不可以" });
  const row = (name, kind, letters, mine) => el("tr", {}, el("th", { scope: "row" }, el("span", { className: `badge ${kind}`, textContent: name })),
    ...options.all_accounts.map((a) => mark(letters.includes(a))), mine === null ? el("td") : mark(mine));
  return el("table", {},
    el("caption", { textContent: "目前可使用的帳別" }),
    el("thead", {}, el("tr", {}, ...["功能權限", ...options.all_accounts, "本人的資料"].map((t) => el("th", { scope: "col", textContent: t })))),
    el("tbody", {}, row("查詢", "read", canRead, null), row("新增", "add", add, null), row("修改", "mod", mod, own), row("刪除", "del", del, own), row("核定", "approve", options.approve, null)));
}
function showRights(open) { $("rights").hidden = !open; $("who").setAttribute("aria-expanded", open); }
$("who").onclick = () => showRights($("rights").hidden);
document.addEventListener("click", (event) => { if (!event.target.closest(".who")) showRights(false); });
document.addEventListener("keydown", (event) => { if (event.key === "Escape" && !$("rights").hidden) { showRights(false); $("who").focus(); } });

$("login").onsubmit = async (event) => {
  event.preventDefault();
  const form = event.target;
  try {
    await api("login", { id: form.id.value ?? "", password: form.password.value });
    form.reset(); $("login-error").textContent = ""; notify("");
    await start();
  } catch (error) { $("login-error").textContent = error.message; }
};
$("logout").onclick = async () => {
  try { await flush(); await api("logout", {}); showLogin("已登出"); } catch (error) { warn(error); }
};

// ---- 表單 ----
function control(name, label, value, choices, extra = {}) {
  const input = choices
    ? el("select", { name }, ...choices.map((c) => el("option", { value: c, textContent: c || "請選擇" })))
    : el("input", { name, autocomplete: "off", ...extra });
  input.value = value ?? "";
  return el("label", {}, label, input);
}
let topStores = [];
function storeButtons() {
  if (!topStores.length) return [];
  return [el("span", { textContent: "常用店名：" }), ...topStores.map((name) => {
    const pick = el("button", { type: "button", textContent: name });
    pick.onclick = () => {
      const input = pick.closest(".fields").querySelector("[name=store]");
      input.value = name; input.dispatchEvent(new Event("input", { bubbles: true }));
    };
    return pick;
  })];
}
async function loadTopStores() { // 只是輔助,讀不到時不影響輸入
  try { topStores = (await api("stores/top")).names; } catch { return; }
  document.querySelectorAll(".quick.stores").forEach((box) => box.replaceChildren(...storeButtons()));
}
let itemInput = null;
function itemPicker(input) {
  if (!options.common_items) return el("div", { className: "quick items" });
  const open = el("button", { type: "button", textContent: "選擇品項…" });
  open.onclick = () => {
    itemInput = input;
    $("item-groups").replaceChildren(...Object.entries(options.common_items).map(([account, names]) =>
      el("section", {}, el("h3", { textContent: options.all_accounts.includes(account) ? `帳別 ${account}` : account }), el("div", { className: "picks" }, ...names.map((name) => {
        const pick = el("button", { type: "button", textContent: name });
        pick.onclick = () => pickItem(name, account);
        return pick;
      })))));
    $("items").showModal();
  };
  return el("div", { className: "quick items" }, el("span", { textContent: "常用品項：" }), open);
}
function pickItem(name, account) { // 填入後仍可編輯;有 <…> 時先選取那一段,直接打字就會取代
  $("items").close();
  const select = itemInput.closest(".line,.fields").querySelector("[name=account]");
  if ([...select.options].some((o) => o.value === account)) select.value = account; // 不分帳別,或沒有該帳別的權限時維持原值
  itemInput.value = name; itemInput.dispatchEvent(new Event("input", { bubbles: true }));
  itemInput.focus();
  const from = name.indexOf("<");
  itemInput.setSelectionRange(from < 0 ? name.length : from, name.length);
}
// 店名、單據末四碼、消費日期、品項或說明合起來判斷是否重複登錄(規則在 validate_fields.py 的 KEY_FIELDS)
const KEY_NOTE = "(重複比對欄位)";
const KEY_RULE = "重複比對欄位：店名、號碼、消費日期、品項都相同時，視為重複登錄。";
// 同一段文字用在兩處:單據末四碼的滑鼠提示、查詢列表「號碼」旁的「?」
const RECEIPT_NOTE = "若登打新單據時，有輸入單據四碼，自動加上 Y 字首，未輸入留白者，自動加上 N 字首區別。" + KEY_NOTE;
$("receipt-note").textContent = RECEIPT_NOTE;
function keyField(label, text, above = false) { // 欄位名稱旁加「比對」標籤,滑鼠移過去顯示說明
  label.firstChild.replaceWith(el("span", {}, label.firstChild.textContent, el("small", { className: "key", textContent: "比對" })));
  label.dataset.tip = text; label.classList.toggle("tip-above", above); label.lastElementChild.setAttribute("aria-description", text);
  return label;
}
// 單據末四碼留白時,在輸入框內顯示系統會產生的號碼(規則同 validate_fields.py 的 check_header),跟著消費日期更新
function receiptControls(v) {
  const receipt = control("receipt", "單據末四碼 (可留空)", v.receipt, null, { maxLength: 4 });
  const day = control("date", "消費日期", v.date, null, { type: "date" });
  const input = day.querySelector("input");
  const show = () => { receipt.querySelector("input").placeholder = "未填時為 " + (input.value ? "N" + input.value.slice(5).replace("-", "") : "N + 月日"); };
  input.addEventListener("input", show); show();
  return [keyField(receipt, RECEIPT_NOTE), keyField(day, KEY_RULE, true)];
}
const headerControls = (v) => [
  keyField(control("store", "店名", v.store, null, { maxLength: 50 }), "最少 2 碼、最多 10 碼。" + KEY_NOTE, true), // 放在上方,才不會蓋住常用店名按鈕
  el("div", { className: "quick stores" }, ...storeButtons()),
  ...receiptControls(v),
  control("claimant", "申報者", v.claimant, ["", ...options.claimants]),
];
const lineControls = (v, accounts) => {
  const item = control("item", "品項或說明", v.item, null, { maxLength: 100 });
  item.className = "item"; keyField(item, KEY_RULE, true);
  const number = { inputMode: "numeric" };
  return [item, itemPicker(item.querySelector("input")), control("qty", "數量", v.qty ?? "1", null, number),
    control("unit", "計價單位", v.unit || "件", options.units),
    control("discount", "折價", v.discount ?? "0", null, number),
    control("amount", "金額 (折價後)", v.amount, null, number),
    control("account", "帳別", v.account, ["", ...accounts])];
};
const read = (root) => Object.fromEntries([...root.querySelectorAll("input,select")].map((i) => [i.name, i.value]));

function addLine(value = {}) {
  const remove = el("button", { type: "button", className: "remove", textContent: "移除" });
  const line = el("div", { className: "line" }, el("span", { className: "no" }), ...lineControls(value, options.scopes.add), remove);
  remove.onclick = () => { line.remove(); if (!$("lines").children.length) addLine(); renumber(); changed(); };
  $("lines").append(line); renumber();
  return line;
}
function renumber() {
  [...$("lines").children].forEach((line, i) => { line.querySelector(".no").textContent = i + 1; });
  const amounts = [...document.querySelectorAll('#lines [name="amount"]')].map((i) => Number(i.value.replace(/,/g, "")) || 0);
  $("total").textContent = amounts.reduce((a, b) => a + b, 0).toLocaleString();
}
function fillDraft(draft) {
  draftId = draft.id ?? null; dirty = false; clearTimeout(saveTimer);
  $("header-fields").replaceChildren(...headerControls(draft.header));
  $("lines").replaceChildren();
  (draft.lines.length ? draft.lines : [{}]).forEach(addLine);
  $("saved").textContent = ""; resetVoice();
}
function dayText(daysAgo = 0) {
  const d = new Date(), pad = (n) => String(n).padStart(2, "0");
  d.setDate(d.getDate() - daysAgo);
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
}
function newDraft() { fillDraft({ header: { date: dayText() }, lines: [] }); }

// ---- 草稿自動儲存 ----
function changed() {
  dirty = true; $("saved").textContent = "尚未儲存";
  clearTimeout(saveTimer); saveTimer = setTimeout(() => flush().catch((e) => { $("saved").replaceChildren(el("span", { className: "error", textContent: e.message })); }), 1000);
}
function flush() { // 依序儲存,避免同一張單產生兩份草稿
  clearTimeout(saveTimer);
  saving = saving.catch(() => {}).then(async () => {
    if (!dirty) return;
    dirty = false;
    try {
      const body = { id: draftId, header: read($("header-fields")), lines: [...$("lines").children].map(read) };
      draftId = (await api("drafts", body)).id;
      if (!dirty) $("saved").textContent = "草稿已儲存";
    } catch (error) { dirty = true; throw error; }
  });
  return saving;
}
$("view-new").addEventListener("input", (event) => {
  if (event.isTrusted) event.target.classList.remove("voiced"); // 自己改過的欄位不用再提醒核對
  renumber(); changed();
});
$("add-line").onclick = () => { addLine().querySelector("input").focus(); changed(); };

async function listDrafts() {
  const { drafts } = await api("drafts");
  $("drafts").replaceChildren(...drafts.filter((d) => d.id !== draftId).map((draft) => {
    const open = el("button", { type: "button", textContent: "繼續編輯" });
    const drop = el("button", { type: "button", textContent: "捨棄" });
    open.onclick = async () => { try { await flush(); fillDraft(draft); await listDrafts(); } catch (e) { warn(e); } };
    drop.onclick = async () => {
      if (!confirm("確定捨棄這份草稿?捨棄後無法復原。")) return;
      try { await api(`drafts/${draft.id}/discard`, {}); await listDrafts(); } catch (e) { warn(e); }
    };
    const name = `${draft.header.store || "未填店名"},${draft.lines.length} 筆,${draft.saved_at} 儲存`;
    return el("div", { className: "draft" }, el("span", { textContent: "未完成草稿:" + name }), el("span", { className: "grow" }), open, drop);
  }));
}

// ---- 語音輸入 ----
// 瀏覽器把聲音轉成文字,伺服器(parse_speech.py)拆成欄位,這裡只負責填入;沒聽到的欄位維持原值
const Recognition = window.SpeechRecognition || window.webkitSpeechRecognition;
const VOICE = { header: $("voice-header"), lines: $("voice-lines") };
const VOICE_TEXT = { header: VOICE.header.textContent, lines: VOICE.lines.textContent };
const VOICE_ERRORS = { "not-allowed": "瀏覽器沒有麥克風權限，請在網址列左邊的網站設定允許麥克風", "audio-capture": "找不到麥克風",
  "no-speech": "沒有聽到聲音，請再試一次", network: "連不到瀏覽器的語音服務，請確認網路" };
const SPOKEN = { store: "店名", receipt: "單據末四碼", date: "消費日期", claimant: "申報者",
  item: "品項", qty: "數量", unit: "計價單位", discount: "折價", amount: "金額", account: "帳別" };
const NEEDED = { header: ["store", "date", "claimant"], lines: ["item", "amount", "account"] };
const PHONE = /Android|iPhone|iPad/.test(navigator.userAgent); // 手機的連續辨識會重複傳回前面的內容
function joinSpoken(results) {
  const parts = [];
  for (const text of [...results].map((r) => r[0].transcript.trim())) {
    if (PHONE && parts.length && text.startsWith(parts.at(-1))) parts.pop();
    parts.push(text);
  }
  return parts.join(" ");
}
let listening = null, formTurn = 0, voicedLine = null; // formTurn:換了一張單後,上一張單的語音結果就不能再填入
function heard(part, ...rows) {
  $("heard-" + part).replaceChildren(...rows.filter(Boolean).map(([text, cls = ""]) => el("p", { textContent: text, className: cls })));
  $("heard-" + part).hidden = !rows.length;
}
function voiceBusy(part) { // 聆聽和拆欄位期間,不能開始另一段語音或預覽
  for (const name in VOICE) {
    VOICE[name].disabled = !!part && name !== part; VOICE[name].classList.toggle("listening", name === part);
    VOICE[name].textContent = name === part ? "● 聆聽中，說完請點一下" : VOICE_TEXT[name];
  }
  $("preview").disabled = !!part;
}
function stopVoice() { // 放棄這一段,不填入
  if (!listening) return;
  const recognition = listening; listening = null;
  recognition.abort(); voiceBusy(null);
}
function resetVoice() { stopVoice(); formTurn++; voicedLine = null; heard("header"); heard("lines"); }
function startVoice(part) {
  if (listening) return listening.stop(); // 說完了
  const recognition = listening = new Recognition(), turn = formTurn;
  let spoken = "", problem = "", timer;
  Object.assign(recognition, { lang: "zh-TW", continuous: !PHONE, interimResults: true });
  recognition.onresult = (event) => {
    spoken = joinSpoken(event.results);
    if (listening === recognition) heard(part, [`聽到：「${spoken}」`]);
    clearTimeout(timer); timer = setTimeout(() => recognition.stop(), 3000); // 停頓 3 秒視為說完
  };
  recognition.onerror = (event) => { problem = VOICE_ERRORS[event.error] ?? `語音辨識沒有成功 (${event.error})`; };
  recognition.onend = async () => {
    clearTimeout(timer);
    if (listening !== recognition) return;
    listening = null; VOICE[part].disabled = true; VOICE[part].textContent = "處理中…";
    try {
      if (!spoken.trim()) return heard(part, [problem || VOICE_ERRORS["no-speech"], "lack"]);
      const { entries } = await api("speech", { part, text: spoken });
      if (turn === formTurn) fillSpoken(part, spoken, entries);
    } catch (error) {
      if (turn === formTurn) heard(part, [`聽到：「${spoken}」`], [error.message, "lack"]);
    } finally { voiceBusy(null); }
  };
  voiceBusy(part); heard(part, ["請開始說話…"]);
  try { recognition.start(); } catch (error) { stopVoice(); heard(part, [`語音辨識沒有成功 (${error.name})`, "lack"]); }
}
function fillFields(root, fields) { // 回傳 [已填入的說明, 沒辦法填入的說明]
  const done = [], failed = [];
  for (const name of Object.keys(SPOKEN).filter((n) => n in fields)) {
    const input = root.querySelector(`[name=${name}]`), value = fields[name];
    if (input.options && ![...input.options].some((o) => o.value === value)) { failed.push(`沒有${SPOKEN[name]} ${value} 的新增權限`); continue; }
    input.value = value; input.classList.add("voiced"); input.dispatchEvent(new Event("input", { bubbles: true }));
    done.push(`${SPOKEN[name]} ${value || "(留白)"}`);
  }
  return [done, failed];
}
function lineFor(fields, single) { // 只補說金額、帳別等時,填到剛才那一筆;有品項時用空白的那一筆,沒有就增加一筆
  const lines = [...$("lines").children];
  if (single && !fields.item) return voicedLine?.isConnected ? voicedLine : lines.at(-1);
  return lines.find((line) => !read(line).item && !read(line).amount) ?? addLine();
}
function fillSpoken(part, spoken, entries) {
  const rows = [[`聽到：「${spoken}」`]];
  document.querySelectorAll((part === "header" ? "#header-fields" : "#lines") + " .voiced").forEach((i) => i.classList.remove("voiced"));
  for (const { fields, notes, unused = [] } of entries) {
    const root = part === "header" ? $("header-fields") : lineFor(fields, entries.length === 1);
    if (part === "lines") voicedLine = root;
    const [done, failed] = fillFields(root, fields), now = read(root);
    const lack = NEEDED[part].filter((name) => !now[name].trim()).map((name) => SPOKEN[name]);
    const title = part === "lines" ? `第 ${root.querySelector(".no").textContent} 筆` : "";
    if (done.length) rows.push([`${title}已填入：${done.join("、")}`, "good"]);
    const problems = [...failed, ...notes, ...(unused.length ? [`沒有用到「${unused.join("、")}」`] : [])];
    if (problems.length) rows.push([title + (title && "：") + problems.join("；")]);
    if (lack.length) rows.push([`${title}還缺：${lack.join("、")} (可以再按一次語音，只說這幾項)`, "lack"]);
  }
  if (!entries.length) rows.push(["聽不出可以填入的欄位，請再說一次", "lack"]);
  heard(part, ...rows);
}
for (const part in VOICE) {
  VOICE[part].title = "聲音由瀏覽器送到 Google (Chrome) 或 Microsoft (Edge) 轉成文字";
  VOICE[part].onclick = () => startVoice(part);
  if (!Recognition) { VOICE[part].disabled = true; VOICE[part].title = VOICE[part].textContent = "這個瀏覽器不支援語音，請改用 Chrome 或 Edge"; }
}

// ---- 唯讀預覽 ----
let commit = null;
function table(columns, rows) {
  return el("table", {}, el("thead", {}, el("tr", {}, ...columns.map((c) => el("th", { textContent: c.label, className: c.cls ?? "" }, ...(c.extra ? [c.extra] : []))))),
    el("tbody", {}, ...rows));
}
const cell = (value, cls = "") => el("td", { textContent: value ?? "", className: cls });
function review({ title, body, ok, error, button, action, style = "primary" }) { // style:確認按鈕的樣式,修改用 mod(橘)、刪除用 danger(紅)
  $("review-title").textContent = title; $("review-body").replaceChildren(...body);
  $("review-error").textContent = error; $("confirm").textContent = button; $("confirm").className = style;
  $("confirm").disabled = !ok; commit = action;
  if (!$("review").open) $("review").showModal();
}
$("confirm").onclick = async () => {
  $("confirm").disabled = true;
  try {
    const { message } = await commit();
    $("review").close(); $("edit").close(); notify(message); window.scrollTo(0, 0);
  } catch (error) {
    if (error.data?.preview) error.retry?.(error.data.preview);
    $("review-error").textContent = error.message;
    $("confirm").disabled = error.status < 500; // 只有連線或系統錯誤才允許直接重試
  }
};
const LABELS = { 申報號碼: "號碼", 申報帳別: "帳別", 日期: "消費日期", 建檔人員: "建檔記錄", 異動人員: "異動記錄", 核定時戳: "核定記錄" }; // 只改網頁顯示,Google Sheet 的欄位名稱不變
const labelOf = (field) => LABELS[field] ?? field;
const LINE_COLUMNS = ["品項或說明", "數量", "計價單位", "折價", "金額", "申報帳別"];
const NUMERIC = ["數量", "折價", "金額"];

function showDraftReview(preview) {
  const first = preview.rows[0]?.row ?? {};
  const summary = el("p", { textContent: ["店名", "申報號碼", "日期", "申報者"].map((f) => `${labelOf(f)}:${first[f] || "未填"}`).join("  ") });
  const columns = [{ label: "筆" }, ...LINE_COLUMNS.map((c) => ({ label: labelOf(c), cls: NUMERIC.includes(c) ? "num" : "" })), { label: "比對結果" }];
  const rows = preview.rows.map(({ row, errors }) => el("tr", { className: errors.length ? "bad" : "" }, cell(row["項次"]),
    ...LINE_COLUMNS.map((c) => cell(row[c], NUMERIC.includes(c) ? "num" : c === "品項或說明" ? "wrap" : "")),
    cell(errors.join("\n") || (preview.header_errors.length ? "待單頭修正後比對" : "通過"), "wrap")));
  review({
    title: "寫入前預覽", ok: preview.ok, button: `確定，寫入 ${preview.rows.length} 筆`,
    body: [summary, ...(preview.notice ? [el("p", { className: "draft", textContent: preview.notice })] : []), el("div", { className: "scroll" }, table(columns, rows))],
    error: preview.ok ? "" : [...preview.header_errors, "比對未通過,整張單都不會寫入。請返回修改。"].join("\n"),
    action: async () => {
      try {
        const result = await api(`drafts/${draftId}/commit`, { token: preview.token });
        newDraft(); loadTopStores(); await listDrafts().catch(() => {});
        return result;
      } catch (error) { throw Object.assign(error, { retry: showDraftReview }); }
    },
  });
}
async function previewDraft() {
  dirty = true;
  await flush();
  const preview = await api(`drafts/${draftId}/preview`, {});
  if (preview.unknown_store) return askStore(preview.unknown_store, previewDraft);
  showDraftReview(preview);
}
$("preview").onclick = async () => {
  notify(""); $("preview").disabled = true;
  try { await previewDraft(); } catch (error) { warn(error); } finally { $("preview").disabled = false; }
};

// ---- 店名字典 ----
let afterStore = null;
async function askStore(alias, next) {
  const { names } = await api("stores");
  $("store-alias").textContent = alias; $("store-error").textContent = "";
  $("store-names").replaceChildren(...names.map((value) => el("option", { value })));
  const input = $("store").querySelector("input");
  input.value = [...alias].length >= 2 && [...alias].length <= 10 ? alias : "";
  afterStore = next; $("store").showModal();
}
$("store").querySelector("form").onsubmit = async (event) => {
  event.preventDefault();
  try {
    await api("stores", { alias: $("store-alias").textContent, standard: event.target.standard.value });
    $("store").close(); await afterStore();
  } catch (error) { $("store-error").textContent = error.message; if (!$("store").open) warn(error); }
};

// ---- 查詢、修改、刪除 ----
// 查詢列表和審核清單共用的欄位。人員欄位在同一格內附上時戳:第一行人員,第二行時戳
const RECORD_FIELDS = ["日期", "店名", "申報號碼", "申報者", ...LINE_COLUMNS, "建檔人員", "異動人員", "核定時戳"];
const STRONG = ["日期", "店名", "申報號碼", "品項或說明", "金額"];
const STATES = { pending: "待核定", approved: "已核定", rejected: "已退件", deleted: "已刪除" };
const BADGES = { ...STATES, rejected: "已退", deleted: "已刪" }; // 列表標籤用的短名稱;已核定的改寫認列碼
const isPerson = (c) => c === "建檔人員" || c === "異動人員";
const personCell = (who, when, none) => (who || when
  ? el("td", { className: "person log" }, el("b", { textContent: who }), el("small", { textContent: when })) : cell(none, "untouched log"));
function approvalCell(row) { // 第一行是狀態標籤,待核定和已刪除以外的狀態加上核定人員;第二行是時戳。已核定的在認列碼前面標註月結年月
  const state = row["核定狀態"], who = state === "pending" || state === "deleted" ? "" : row["核定人員"];
  const badge = el("span", { className: `badge state ${state in STATES ? state : "other"}`, textContent: (state === "approved" && row.code) || (BADGES[state] ?? state) });
  const month = state === "approved" && row.month ? [el("span", { className: "badge state month", textContent: row.month, title: "月結年月" })] : [];
  return el("td", { className: "person approval" }, el("b", {}, ...month, ...(state ? [badge] : []), who), el("small", { textContent: row["核定時戳"] }));
}
// 審核清單的已核定資料有 category(例如 A10 食物品水):第一行是中分類標籤,底色依帳別;第二行是品項或說明
const itemCell = (row) => el("td", { className: "wrap strong" }, el("span", { className: `badge cat cat-${row.category[0]}`, textContent: row.category }), el("div", { textContent: row["品項或說明"] }));
const recordColumns = (extra = () => null) => RECORD_FIELDS.map((c) => ({
  label: labelOf(c), extra: extra(c), cls: NUMERIC.includes(c) ? "num" : isPerson(c) ? "log" : c === "核定時戳" ? "approval" : "" }));
const recordCells = (row) => RECORD_FIELDS.map((c) => (isPerson(c) ? personCell(row[c], row[c.replace("人員", "時戳")], c === "異動人員" ? "(無刪修紀錄)" : "")
  : c === "核定時戳" ? approvalCell(row)
  : c === "品項或說明" && row.category ? itemCell(row)
  : cell(row[c], (NUMERIC.includes(c) ? "num" : c === "品項或說明" ? "wrap" : "") + (STRONG.includes(c) ? " strong" : ""))));
let searches = 0;
async function loadRecords() {
  const turn = ++searches, { q, start, end } = $("search");
  const all = activeRange === "0"; // 全部日期時不設限,欄位只顯示資料的起訖
  const { total, deleted, rows, latest_month = "", first_date = "", last_date = "" } = await api("records?" +
    new URLSearchParams({ q: q.value, start: all ? "" : start.value, end: all ? "" : end.value, hide: hiddenStates().join(","), accounts: pickedAccounts.join(",") }));
  if (turn !== searches) return; // 已經有更新的查詢,不要用舊結果蓋掉
  if (all && activeRange === "0") { start.value = first_date; end.value = last_date; }
  showMonths(latest_month);
  const count = (total ? "依【消費日期】由新到舊排列，" : "") + `共 ${total} 筆` + (deleted ? ` (含已刪除 ${deleted} 筆)` : "");
  $("count").textContent = total > rows.length ? `${count},只顯示最新 ${rows.length} 筆,請用搜尋縮小範圍` : count;
  const helpBadge = (title, dialog) => {
    const button = el("button", { type: "button", className: "why", textContent: "?", title, ariaLabel: title });
    button.setAttribute("aria-label", title); button.onclick = () => $(dialog).showModal();
    return button;
  };
  const columns = [{ label: "是否異動", cls: "log", extra: helpBadge("無法異動的原因", "why") },
    ...recordColumns((c) => (c === "申報號碼" ? helpBadge("號碼的說明", "receipt-info") : null))];
  $("records").replaceChildren(rows.length ? table(columns, rows.map((row) => {
    const edit = el("button", { type: "button", className: "mod", textContent: "修改" });
    const drop = el("button", { type: "button", className: "del", textContent: "刪除" });
    edit.onclick = () => openEdit(row);
    drop.onclick = () => previewChange(row, "delete", {}).catch(warn);
    return el("tr", { className: row.deleted ? "gone" : "" }, el("td", { className: "log" }, ...(row.can_mod ? [edit, " "] : []), ...(row.can_del ? [drop] : []), row.deleted ? "已刪除" : row.expired ? "已無法異動" : row.can_mod || row.can_del ? "" : "僅供查詢"), ...recordCells(row));
  })) : el("p", { className: "muted", textContent: "沒有符合的資料" }));
}
let activeRange = "0"; // "30" 是最近 30 日、"202612" 是年月、"0" 是全部、null 是手動輸入的日期
function markRange(range) {
  activeRange = range;
  document.querySelectorAll("[data-range]").forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.range === range)));
}
function applyRange(range, from, to) {
  $("search").start.value = from; $("search").end.value = to;
  markRange(range); notify("");
  loadRecords().catch(warn);
}
document.querySelectorAll("[data-range]").forEach((button) => {
  const days = Number(button.dataset.range);
  button.onclick = () => applyRange(button.dataset.range, days ? dayText(days - 1) : "", days ? dayText() : ""); // 含今天共 N 天
});
// 資料狀態:兩個按鈕各自開關,預設都保留
const keepButtons = [...document.querySelectorAll("[data-keep]")];
const hiddenStates = () => keepButtons.filter((b) => b.getAttribute("aria-pressed") === "false").map((b) => b.dataset.keep);
const keepAllStates = () => keepButtons.forEach((b) => b.setAttribute("aria-pressed", "true"));
keepButtons.forEach((button) => {
  button.onclick = () => {
    button.setAttribute("aria-pressed", String(button.getAttribute("aria-pressed") === "false"));
    notify(""); loadRecords().catch(warn);
  };
});
// 申報帳別:可以複選,一個都沒選就是全部
let pickedAccounts = [];
function showAccounts() {
  const button = (name, on, pick) => {
    const b = el("button", { type: "button", textContent: name });
    b.setAttribute("aria-pressed", String(on));
    b.onclick = () => {
      pickedAccounts = pick; showAccounts(); notify("");
      [...$("accounts").querySelectorAll("button")].find((x) => x.textContent === name).focus();
      loadRecords().catch(warn);
    };
    return b;
  };
  const canRead = options.scopes.read;
  $("accounts").hidden = canRead.length < 2; // 只有一個帳別時不需要篩選
  $("accounts").replaceChildren(el("span", { className: "hint", textContent: "帳別快選：" }), button("全部", !pickedAccounts.length, []),
    ...canRead.map((a) => button(a, pickedAccounts.includes(a),
      pickedAccounts.includes(a) ? pickedAccounts.filter((x) => x !== a) : [...pickedAccounts, a])));
}
function showMonths(latest) { // latest 例如 2026-12:列出這個月和前兩個月
  const [year, month] = latest.split("-").map(Number), pad = (n) => String(n).padStart(2, "0");
  $("months").replaceChildren(...(latest ? [0, 1, 2] : []).map((back) => {
    const first = new Date(year, month - 1 - back, 1), last = new Date(year, month - back, 0);
    const prefix = `${first.getFullYear()}-${pad(first.getMonth() + 1)}`, name = prefix.replace("-", "");
    const button = el("button", { type: "button", textContent: name });
    button.dataset.range = name;
    button.onclick = () => applyRange(name, `${prefix}-01`, `${prefix}-${pad(last.getDate())}`);
    return button;
  }));
  markRange(activeRange);
}
for (const name of ["start", "end"]) $("search")[name].addEventListener("input", () => markRange($("search").start.value || $("search").end.value ? null : "0"));
$("search").onsubmit = (event) => { event.preventDefault(); notify(""); loadRecords().catch(warn); };

let editing = null;
function openEdit(row) {
  editing = row;
  const number = row["申報號碼"];
  $("edit-header").replaceChildren(
    ...headerControls({ store: row["店名"], receipt: number.startsWith("Y") ? number.slice(1) : "", date: row["日期"], claimant: row["申報者"] }));
  $("edit-line").replaceChildren(
    ...lineControls({ item: row["品項或說明"], qty: row["數量"], unit: row["計價單位"], discount: row["折價"], amount: row["金額"], account: row["申報帳別"] },
      options.all_accounts.filter((a) => a === row["申報帳別"] || options.scopes.add.includes(a))));
  $("whole").checked = false; $("whole-option").hidden = !row.siblings;
  $("whole-label").textContent = `店名、單據、日期、申報者同時套用到同一張單的其他 ${row.siblings} 筆`;
  $("edit").showModal();
}
$("edit").querySelector("form").onsubmit = (event) => {
  event.preventDefault();
  previewChange(editing, "update", read($("edit-fields")), $("whole").checked).catch((e) => { $("edit").close(); warn(e); });
};
async function previewChange(row, action, fields, whole = false) {
  notify("");
  const path = `records/${row.record_id}/`, body = { action, fields, version: row.version, whole };
  const show = (preview) => {
    const rows = preview.fields.map((f) => el("tr", { className: f.changed ? "changed" : "" }, cell(labelOf(f.name)), cell(f.old, "wrap"), cell(f.new, "wrap")));
    const others = preview.others.flatMap((o) => o.fields.map((f) => el("tr", { className: "changed" },
      cell(o.number), cell(o.item, "wrap"), cell(labelOf(f.name)), cell(f.old), cell(f.new))));
    review({
      style: action === "delete" ? "danger" : "mod", title: action === "delete" ? "刪除前預覽" : "修改前預覽", ok: preview.ok, button: action === "delete" ? "確定，刪除這一筆" : preview.others.length ? `確定，修改 ${preview.count} 筆` : "確定，修改這一筆",
      body: [...preview.notice.split("\n").filter(Boolean).map((textContent) => el("p", { className: "draft", textContent })),
        el("div", { className: "scroll" }, table([{ label: "欄位" }, { label: "目前" }, { label: "變更後" }], rows)),
        ...(others.length ? [el("h2", { textContent: `同一張單的其他 ${preview.others.length} 筆也會修改` }),
          el("div", { className: "scroll" }, table(["項次", "品項或說明", "欄位", "目前", "變更後"].map((label) => ({ label })), others))] : [])],
      error: preview.errors.join("\n"),
      action: async () => {
        try {
          const result = await api(path + "commit", { ...body, token: preview.token });
          await loadRecords().catch(() => {});
          return result;
        } catch (error) { throw Object.assign(error, { retry: show }); }
      },
    });
  };
  const preview = await api(path + "preview", body);
  if (preview.unknown_store) return askStore(preview.unknown_store, () => previewChange(row, action, fields, whole));
  show(preview);
}

// ---- 審核作業 ----
const DECISIONS = { approved: { verb: "核定", button: "audit-approve", style: "primary" }, rejected: { verb: "退件", button: "audit-reject", style: "danger" } };
let auditState = "pending", auditRows = [], audits = 0;
const pickedRows = () => auditRows.filter((row) => row.box.checked);
// 篩選條件:auditRange 和查詢頁的 activeRange 相同("0" 是全部、null 是手動輸入的日期);auditMonth、auditAccount 空白是全部
let auditRange = "0", auditMonth = "", auditAccount = "";
const AUDIT_RANGES = [["30", "最近30日"], ["60", "最近60日"], ["90", "最近90日"], ["0", "全部日期"]];
function resetAudit() {
  audits++; auditState = "pending"; auditRange = "0"; auditMonth = ""; auditAccount = ""; auditRows = []; $("audit-search").reset();
  for (const id of ["audit-list", "audit-states", "audit-months", "audit-accounts", "audit-ranges"]) $(id).replaceChildren();
}
function auditFailed(error) { // 讀取失敗時把原因寫在清單的位置,才不會看起來像沒有資料
  warn(error); auditRows = []; showPicked();
  $("audit-list").replaceChildren(el("p", { className: "error", textContent: `讀取失敗：${error.message}` }));
}
function reloadAudit() { notify(""); loadAudit().catch(auditFailed); }
function showChoices(id, hint, choices, current, pick) { // 一排快選按鈕;choices 是 [值, 文字]
  $(id).replaceChildren(el("span", { className: "hint", textContent: hint }), ...choices.map(([value, label]) => {
    const button = el("button", { type: "button", textContent: label, onclick: () => { pick(value); reloadAudit(); } });
    button.setAttribute("aria-pressed", String(value === current));
    return button;
  }));
}
const showRanges = () => showChoices("audit-ranges", "日期區間快選：", AUDIT_RANGES, auditRange, (days) => {
  auditRange = days;
  $("audit-search").start.value = days === "0" ? "" : dayText(days - 1); $("audit-search").end.value = days === "0" ? "" : dayText(); // 含今天共 N 天
});
$("audit-search").onsubmit = (event) => { event.preventDefault(); reloadAudit(); };
for (const name of ["start", "end"]) $("audit-search")[name].oninput = () => { auditRange = null; showRanges(); };
async function loadAudit() {
  const turn = ++audits, { q, start, end } = $("audit-search"), anyDay = auditRange === "0"; // 全部日期時不設限,欄位只顯示資料的起訖
  const { counts, rows, months, first_date, last_date } = await api("approvals?" + new URLSearchParams({
    state: auditState, q: q.value, start: anyDay ? "" : start.value, end: anyDay ? "" : end.value, month: auditMonth, account: auditAccount }));
  if (turn !== audits) return; // 已經換成別的條件,不要用舊結果蓋掉
  if (anyDay && auditRange === "0") { start.value = first_date; end.value = last_date; }
  showRanges();
  showChoices("audit-months", "月結年月快選：", [["", "全部"], ...months.map((m) => [m, m])], auditMonth, (month) => { auditMonth = month; });
  if (!months.length) $("audit-months").append(el("span", { className: "hint", textContent: "核定後才會出現月份" }));
  $("audit-accounts").hidden = options.approve.length < 2; // 一次只能核定一個帳別,所以單選;只有一個帳別時不需要篩選
  showChoices("audit-accounts", "帳別快選：", [["", "全部"], ...options.approve.map((a) => [a, a])], auditAccount, (account) => { auditAccount = account; });
  counts.all = Object.values(counts).reduce((sum, n) => sum + n, 0);
  const name = auditState === "all" ? "可審核" : STATES[auditState];
  showChoices("audit-states", "核定狀態：", ["all", ...Object.keys(STATES).filter((state) => state in counts)].map((state) => [state, `${STATES[state] ?? "全部"} ${counts[state]} 筆`]), auditState, (state) => { auditState = state; });
  auditRows = rows.map((row, i) => ({ ...row, box: el("input", { type: "checkbox", ariaLabel: `選取 ${row["店名"]} ${row["品項或說明"]}`, onchange: () => pickRow(auditRows[i]) }) }));
  const all = el("input", { type: "checkbox", id: "audit-all", ariaLabel: "全選" });
  all.onchange = () => pickAll(all.checked);
  $("audit-list").replaceChildren(rows.length ? table([{ label: "", extra: all, cls: "pick" }, ...recordColumns()],
    auditRows.map((row) => el("tr", {}, el("td", { className: "pick" }, el("label", {}, row.box)), ...recordCells(row))))
    : el("p", { className: "muted", textContent: q.value.trim() || !anyDay || auditMonth || auditAccount ? `沒有符合條件的${name}資料`
      + (auditMonth && auditState === "pending" ? "。待核定的資料還沒有月結年月，請改看「已核定」" : "") : `沒有${name}的資料` }));
  for (const state in DECISIONS) $(DECISIONS[state].button).hidden = state === auditState;
  showPicked(counts[auditState] > rows.length ? `只顯示最新 ${rows.length} 筆，` : "");
}
const pickedText = (rows) => `已選 ${rows.length} 筆，合計 ${rows.reduce((sum, row) => sum + (Number(row["金額"]) || 0), 0).toLocaleString()} 元`;
// 認列碼包含帳別,所以能核定的清單一次只能選同一個帳別。勾到別的帳別時不勾選,並在表格正上方說明原因
const canApprove = () => !$("audit-approve").hidden;
const otherAccount = (row, picked) => canApprove() && Boolean(picked) && row["申報帳別"] !== picked["申報帳別"];
function pickRow(row) {
  const picked = pickedRows().find((other) => other !== row);
  if (!row.box.checked || !otherAccount(row, picked)) return showPicked();
  row.box.checked = false;
  const [mine, now] = [row["申報帳別"], picked["申報帳別"]];
  showPicked("", `「${row["品項或說明"]}」是帳別 ${mine}，不能和已勾選的帳別 ${now} 一起核定。請先核定帳別 ${now}，或取消勾選後再選帳別 ${mine}。`);
}
function pickAll(checked) { // 已經勾了一筆時,全選只選和它相同帳別的
  const picked = pickedRows()[0], accounts = [...new Set(auditRows.map((row) => row["申報帳別"]))].sort();
  const blocked = checked && !picked && canApprove() && accounts.length > 1;
  for (const row of auditRows) row.box.checked = checked && !blocked && !otherAccount(row, picked);
  showPicked("", blocked ? `不能全選，因為清單裡有不同的帳別（${accounts.join("、")}），要分開核定。請先勾選一筆，再按全選，就會選取同帳別的資料。` : "");
}
function showPicked(note = "", error = "") {
  const rows = pickedRows();
  for (const row of auditRows) row.box.closest("tr")?.classList.toggle("other", otherAccount(row, rows[0]));
  $("audit-picked").textContent = note + pickedText(rows);
  for (const [state, { button, verb }] of Object.entries(DECISIONS)) { // 看全部時可能選到已經是該狀態的資料,要先取消勾選
    const done = rows.filter((row) => row["核定狀態"] === state).length;
    $(button).disabled = !rows.length || done > 0;
    if (done) $("audit-picked").append(el("span", { className: "error", textContent: `。其中 ${done} 筆${STATES[state]}，不能再${verb}` }));
  }
  $("audit-note").classList.toggle("shown", rows.length > 1 && canApprove() && !error); // 選兩筆以上、而且能核定時才提醒
  $("audit-error").textContent = error;
  const all = $("audit-all");
  if (all) { all.checked = rows.length > 0 && rows.length === auditRows.filter((row) => !otherAccount(row, rows[0])).length; all.indeterminate = rows.length > 0 && !all.checked; }
}
async function confirmAudit(decision) {
  const rows = pickedRows(), { verb, style } = DECISIONS[decision];
  const send = async (body) => {
    try { return await api("approvals", { decision, ...body }); }
    finally { await loadAudit().catch(() => {}); } // 失敗時也重新讀取,別人可能剛改過
  };
  if (decision === "approved") return confirmSettle(rows, send, { title: `${verb}前確認`, button: `確定，${verb} ${rows.length} 筆`, style });
  const columns = ["日期", "店名", "申報號碼", "申報者", "品項或說明", "金額", "申報帳別"];
  notify("");
  review({
    title: `${verb}前確認`, ok: true, error: "", style, button: `確定，${verb} ${rows.length} 筆`,
    body: [el("p", { textContent: pickedText(rows) }),
      el("div", { className: "scroll" }, table(columns.map((c) => ({ label: labelOf(c), cls: NUMERIC.includes(c) ? "num" : "" })),
        rows.map((row) => el("tr", {}, ...columns.map((c) => cell(row[c], NUMERIC.includes(c) ? "num" : c === "品項或說明" ? "wrap" : ""))))))],
    action: () => send({ items: rows.map(({ record_id, version }) => ({ record_id, version })) }),
  });
}
// 核定要先填結算資料:月結年月和認列碼整批共用,中分類和認列說明每筆各自填
async function confirmSettle(rows, send, dialog) {
  const load = (month) => api("approvals/options", { ids: rows.map((row) => row.record_id), month });
  let { month, codes, error, categories, settled } = await load(""), loads = 0;
  const monthInput = el("input", { id: "settle-month", value: month, maxLength: 6, inputMode: "numeric", autocomplete: "off" });
  // 認列碼預先填入建議取號,可以改;codes 是目前的建議取號 {帳別: 認列碼},同一批只會有一個帳別
  const account = rows[0]["申報帳別"], codeHint = el("span", { className: "muted" });
  const codeInput = el("input", { className: "settle-code", maxLength: 5, autocomplete: "off", spellcheck: false, oninput: check });
  const code = () => codeInput.value.normalize("NFKC").trim().toUpperCase();
  const inputs = rows.map((row) => ({
    row, category: el("select", { ariaLabel: `${row["品項或說明"]} 的中分類`, onchange: check }),
    note: el("input", { value: settled[row.record_id]?.note || "無", maxLength: 100, placeholder: "無", onfocus: (e) => e.target.select(), ariaLabel: `${row["品項或說明"]} 的認列說明` }) }));
  const monthOk = () => /^20\d\d(0[1-9]|1[0-2])$/.test(monthInput.value.trim());
  function check() {
    const mm = monthInput.value.trim().slice(4);
    const codeOk = new RegExp(`^${mm}${account}(0[1-9]|[1-9]\\d)$`).test(code());
    $("review-error").textContent = codeOk ? "" : monthOk() && codeInput.value && !codeInput.readOnly ? `認列碼要是 ${mm}${account} 加流水號 2 碼，例如 ${mm}${account}01` : error;
    $("confirm").disabled = !monthOk() || !codeOk || inputs.some(({ category }) => !category.value);
  }
  function suggest(loading = false) { // 月份改變時認列碼的月別也要跟著換,所以重新填入建議取號
    codeInput.value = codes[account] ?? ""; codeInput.readOnly = loading;
    codeHint.textContent = `(建議取號：${codes[account] ?? (loading ? "…" : "無")})`;
    check();
  }
  function fill() { // 已停用的中分類不列出,所以月份改變時要重新產生選項
    const at = monthInput.value.trim();
    for (const { row, category } of inputs) {
      const keep = category.value || settled[row.record_id]?.category;
      const usable = categories.filter((c) => c.code[0] === row["申報帳別"] && c.start <= at && at <= (c.end || "999999"));
      category.replaceChildren(el("option", { value: "", textContent: "請選擇" }), ...usable.map((c) => el("option", { value: c.code, textContent: `${c.code} ${c.name}` })));
      category.value = usable.some((c) => c.code === keep) ? keep : "";
    }
  }
  monthInput.oninput = async () => {
    const turn = ++loads;
    codes = {}; error = ""; suggest(true); // 新的建議取號回來之前不能送出
    if (!monthOk()) return; // 還沒打完時不動中分類,才不會清掉已選的
    fill();
    try {
      const fresh = await load(monthInput.value.trim());
      if (turn === loads) ({ codes, error } = fresh);
    } catch (problem) { if (turn === loads) error = problem.message; }
    if (turn === loads) suggest();
  };
  const columns = ["品項或說明", "金額", "申報帳別"], rest = ["日期", "店名", "申報號碼", "申報者"];
  const plain = (row) => (c) => cell(row[c], NUMERIC.includes(c) ? "num" : c === "品項或說明" ? "wrap" : "");
  const heads = (list) => list.map((c) => ({ label: labelOf(c), cls: NUMERIC.includes(c) ? "num" : "" }));
  review({
    ...dialog, ok: false, error: "",
    body: [el("p", { textContent: pickedText(rows) }),
      el("div", { className: "settle-top" }, el("label", { textContent: "月結年月" }, monthInput),
        el("span", { className: "settle-field" }, el("label", { textContent: "認列碼" }, codeInput), codeHint)),
      el("div", { className: "scroll settle" }, table([...heads(columns), { label: "中分類" }, { label: "認列說明" }, ...heads(rest)],
        inputs.map(({ row, category, note }) => el("tr", {}, ...columns.map(plain(row)), el("td", {}, category), el("td", {}, note), ...rest.map(plain(row))))))],
    action: () => send({ month: monthInput.value.trim(), codes: { [account]: code() }, suggested: codes, items: inputs.map(({ row, category, note }) => ({ record_id: row.record_id, version: row.version, category: category.value, note: note.value })) }),
  });
  fill(); suggest();
}
for (const decision in DECISIONS) $(DECISIONS[decision].button).onclick = () => confirmAudit(decision).catch(warn);

// ---- 下載結算資料:在視窗裡選條件,先看筆數再下載 ----
async function openDownload() {
  let ready = null, loads = 0;
  const option = (value, text = value) => el("option", { value, textContent: text });
  const from = el("select", { onchange: () => refresh() }), to = el("select", { onchange: () => refresh() });
  const accounts = options.all_accounts.map((a) => el("input", { type: "checkbox", value: a, checked: true, onchange: () => refresh() })); // 可複選,預設全選;不受自己的帳別範圍限制
  const validOnly = el("input", { type: "checkbox", onchange: () => refresh() }); // 勾選時檔案只有活頁「結算_valid」
  const summary = el("p", { role: "status" }), others = el("p", { className: "muted" });
  const aboutAll = ({ approved, deleted, pending, rejected }) => { // 活頁「結算_all」的筆數說明
    const rest = [["已刪除", deleted], ["待核定", pending], ["已退件", rejected]].filter(([, n]) => n).map(([label, n]) => `${label} ${n} 筆`).join("、");
    return `共 ${approved + deleted + pending + rejected} 筆${rest ? `，包含${rest} (不限月結年月)` : ""}`;
  };
  const row = (label, ...boxes) => el("span", { className: "check-row", role: "group", ariaLabel: label }, el("span", { textContent: label + "：" }), ...boxes);
  const check = (box, text) => el("label", { className: "check" }, box, text);
  async function refresh(start = from.value, end = to.value) {
    const turn = ++loads, current = () => turn === loads && from.isConnected; // 已改選別的條件或開了別的視窗
    const picked = accounts.filter((box) => box.checked).map((box) => box.value);
    ready = null; $("confirm").disabled = true; $("review-error").textContent = picked.length ? "" : "請至少選一個帳別"; summary.textContent = picked.length ? "讀取中…" : ""; others.textContent = "";
    if (!picked.length) return;
    try {
      const fresh = await api("approvals/file?" + new URLSearchParams({ start, end, accounts: picked.join(), valid: validOnly.checked ? "1" : "" }));
      if (!current()) return;
      for (const [select, value] of [[from, fresh.start], [to, fresh.end]]) {
        select.replaceChildren(...fresh.months.map((m) => option(m))); select.value = value;
      }
      summary.textContent = `結算_valid：已核定 ${fresh.counts.approved} 筆，合計 ${fresh.total.toLocaleString()} 元`;
      others.textContent = !validOnly.checked ? `結算_all：${aboutAll(fresh.counts)}` : "";
      ready = fresh; $("confirm").disabled = !fresh.file;
    } catch (error) { if (current()) { summary.textContent = ""; $("review-error").textContent = error.message; } }
  }
  review({
    title: "下載結算資料 (草稿)", ok: false, error: "", button: "下載 Excel", style: "download",
    body: [el("div", { className: "settle-top" }, el("label", { textContent: "開始月結年月" }, from), el("label", { textContent: "結束月結年月" }, to),
      row("可選帳別", ...accounts.map((box) => check(box, box.value))),
      row("特殊篩選", check(validOnly, "只下載有效結算資料 (排除已刪除/待核定/已退件)"))), summary, others],
    action: () => {
      const url = URL.createObjectURL(new Blob([Uint8Array.from(atob(ready.file), (c) => c.charCodeAt(0))], { type: "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet" }));
      el("a", { href: url, download: ready.name }).click(); setTimeout(() => URL.revokeObjectURL(url), 60000);
      return { message: `已下載 ${ready.name}，結算_valid ${ready.counts.approved} 筆，合計 ${ready.total.toLocaleString()} 元${validOnly.checked ? "" : `；結算_all ${aboutAll(ready.counts)}`}` };
    },
  });
  await refresh(auditMonth, auditMonth); // 月份預設和清單目前的篩選相同
}
$("download").onclick = () => { stopVoice(); notify(""); openDownload(); };

// ---- 分頁與對話框 ----
let activeTab = "new", reviewing = false;
function showMode(review) { // 登錄作業和審核作業共用同一個登入,切換回來時停在原本的分頁
  reviewing = review;
  $("title").textContent = document.title = "家庭記帳平台-" + (review ? "審核作業" : "登錄作業");
  $("switch").replaceChildren("⇄ ", el("span", { textContent: "切換到" }), review ? "登錄作業" : "審核作業"); // 手機上省略「切換到」
  $("main").classList.toggle("reviewing", review); $("tabs").hidden = review; $("view-review").hidden = !review;
  $("download").hidden = !review && options.approve.length > 0; // 沒有核定權限的人進不了審核作業,改在登錄作業下載
  if (review) $("view-new").hidden = $("view-records").hidden = true;
  else showTab(activeTab);
}
$("switch").onclick = async () => {
  stopVoice(); notify(""); showMode(!reviewing); resetAudit();
  try {
    await flush();
    if (reviewing) await loadAudit().catch(auditFailed);
    else if (activeTab === "records") await loadRecords(); // 核定記錄可能剛變動
  } catch (error) { warn(error); }
};
function showTab(name) {
  activeTab = name;
  for (const tab of ["new", "records"]) {
    $("view-" + tab).hidden = tab !== name; $("tab-" + tab).setAttribute("aria-pressed", String(tab === name));
  }
}
$("tab-new").onclick = () => { showTab("new"); };
$("tab-records").onclick = async () => {
  stopVoice(); notify(""); showTab("records");
  try { await flush(); await loadRecords(); } catch (error) { warn(error); }
};
document.querySelectorAll("[data-close]").forEach((b) => { b.onclick = () => b.closest("dialog").close(); });

start();
