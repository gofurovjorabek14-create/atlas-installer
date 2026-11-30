// Проверка расширения «Афина» в node без браузера: служебный скрипт запускается в песочнице с подставными chrome.* и fetch.
// Аргументы: путь к папке исходников, путь к файлу сценария (JSON). Результат — JSON в stdout.
"use strict";
const fs = require("fs");
const path = require("path");
const vm = require("vm");

const dir = process.argv[2];
const scenario = JSON.parse(fs.readFileSync(process.argv[3], "utf8"));

const OWN = "chrome-extension://abcdefghijklmnopabcdefghijklmnop/";

function makeEnv(opts) {
  const mem = { local: Object.assign({}, opts.local || {}), session: {}, managed: opts.managed || {} };
  const calls = [];
  const listeners = [];
  const area = (store) => ({
    get: async (keys) => {
      if (keys == null) return Object.assign({}, store);
      if (typeof keys === "string") return keys in store ? { [keys]: store[keys] } : {};
      if (Array.isArray(keys)) { const o = {}; keys.forEach((k) => { if (k in store) o[k] = store[k]; }); return o; }
      const o = {}; Object.keys(keys).forEach((k) => { o[k] = k in store ? store[k] : keys[k]; }); return o;
    },
    set: async (o) => { Object.assign(store, JSON.parse(JSON.stringify(o))); },
    remove: async (k) => { delete store[k]; },
  });
  const chrome = {
    runtime: { id: "abcdefghijklmnopabcdefghijklmnop", lastError: null, getURL: (p) => OWN + p,
      onMessage: { addListener: (f) => listeners.push(f) }, onInstalled: { addListener() {} }, onStartup: { addListener() {} } },
    storage: { local: area(mem.local), session: area(mem.session), managed: area(mem.managed) },
    scripting: { unregisterContentScripts: async () => {}, registerContentScripts: async (x) => { calls.push({ registered: x.map((s) => s.id) }); } },
    permissions: { contains: async () => true },
  };
  const responses = (opts.responses || []).slice();
  const ctx = {
    chrome, console, URL, AbortController, setTimeout, clearTimeout, atob: (s) => Buffer.from(s, "base64").toString("binary"), escape, decodeURIComponent,
    JSON, Date, Promise, Object, Array, String, RegExp, Error, Math, encodeURIComponent,
    fetch: async (url, init) => {
      calls.push({ fetch: url, init: { method: init.method, headers: init.headers, credentials: init.credentials, redirect: init.redirect } });
      const r = responses.length ? responses.shift() : { status: 200, body: {} };
      return { status: r.status, json: async () => r.body };
    },
  };
  ctx.self = ctx;
  ctx.importScripts = (f) => vm.runInContext(fs.readFileSync(path.join(dir, f), "utf8"), ctx, { filename: f });
  vm.createContext(ctx);
  vm.runInContext(fs.readFileSync(path.join(dir, "background.js"), "utf8"), ctx, { filename: "background.js" });
  const send = (msg, sender) => new Promise((resolve) => {
    let answered = false;
    const ret = listeners[0](msg, Object.assign({ id: chrome.runtime.id }, sender || {}), (r) => { answered = true; resolve(r); });
    if (ret !== true && !answered) resolve(undefined);
  });
  return { send, calls, mem };
}

const TOKEN = "x1." + Buffer.from(JSON.stringify({ exp: 4102444800, sub: "u" })).toString("base64").replace(/=/g, "").replace(/\+/g, "-").replace(/\//g, "_") + ".AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA";
const SERVER = "https://athena.univ.example";
const PORTAL = "https://portal.univ.example";

(async () => {
  const out = {};
  const L = (() => { const c = { self: {}, URL }; c.self = c; vm.createContext(c); vm.runInContext(fs.readFileSync(path.join(dir, "lib.js"), "utf8"), c); return c.AthenaLib; })();
  for (const [k, args] of Object.entries(scenario.lib || {})) out["lib." + k] = args.map((a) => L[k].apply(null, a));

  // 1. без настроек
  let e = makeEnv({});
  out.state_empty = await e.send({ type: "state" });
  // 2. токен только от страницы сервера и только нужной формы
  e = makeEnv({ local: { server: SERVER, enabled: true } });
  out.token_from_server = await e.send({ type: "token", token: TOKEN }, { tab: { url: SERVER + "/app_university.html" } });
  out.token_from_other = await e.send({ type: "token", token: TOKEN }, { tab: { url: "https://evil.example/" } });
  out.token_no_tab = await e.send({ type: "token", token: TOKEN }, {});
  out.token_bad_shape = await e.send({ type: "token", token: "x1.a.b" }, { tab: { url: SERVER + "/app_university.html" } });
  out.token_stored = (e.mem.session.token || {}).value === TOKEN;
  out.token_exp = (e.mem.session.token || {}).exp;
  // 3. запросы к серверу: GET, Bearer, без cookie, без переходов
  e = makeEnv({ local: { server: SERVER, enabled: true }, responses: [{ status: 200, body: { "роль": "руководство", "роль_название": "Руководство вуза", "весь_вуз": true } }, { status: 200, body: { "есть": true } }] });
  await e.send({ type: "token", token: TOKEN }, { tab: { url: SERVER + "/x" } });
  out.state_connected = await e.send({ type: "state" });
  out.api_ok = await e.send({ type: "api", path: "/api/university/status" });
  out.fetch_calls = e.calls.filter((c) => c.fetch);
  out.api_bad_path = await e.send({ type: "api", path: "/api/other" });
  out.api_bad_path2 = await e.send({ type: "api", path: "/api/university/../admin" });
  // 4. 401 стирает токен
  e = makeEnv({ local: { server: SERVER, enabled: true }, responses: [{ status: 401, body: { "почему": "Срок токена истёк." } }] });
  await e.send({ type: "token", token: TOKEN }, { tab: { url: SERVER + "/x" } });
  out.api_401 = await e.send({ type: "api", path: "/api/university/status" });
  out.token_after_401 = !!e.mem.session.token;
  // 5. настройки: страницам-вставкам нельзя; политика сильнее и блокирует
  e = makeEnv({ local: { server: "https://old.example", enabled: true }, managed: { server: SERVER, portal: PORTAL, studentPattern: "[?&]id=(\\d+)" } });
  out.settings_managed = await e.send({ type: "settings" });
  // скрипт-вставка на чужой странице: у неё есть и вкладка, и адрес страницы
  out.save_from_tab = await e.send({ type: "saveSettings", settings: { server: "https://evil.example" } }, { tab: { url: "https://x/" }, url: "https://x/" });
  out.register_from_tab = await e.send({ type: "registerScripts" }, { tab: { url: "https://x/" }, url: "https://x/" });
  out.clear_from_tab = await e.send({ type: "clearToken" }, { tab: { url: "https://x/" }, url: "https://x/" });
  // страница настроек, открытая ВО ВКЛАДКЕ (так её открывает options_ui.open_in_tab): у неё sender.tab есть, и сохранять она обязана мочь
  out.save_locked = await e.send({ type: "saveSettings", settings: { server: "https://evil.example", portal: "https://evil.example", studentPattern: "x", enabled: true, fullBase: true, pageCard: true } },
    { url: OWN + "options.html", tab: { id: 7, url: OWN + "options.html" } });
  out.local_after_save = JSON.parse(JSON.stringify(e.mem.local));
  // окно расширения (всплывающее, не вкладка)
  out.save_from_popup = await e.send({ type: "saveSettings", settings: { enabled: false, fullBase: false, pageCard: false } }, { url: OWN + "popup.html" });
  out.local_after_popup = JSON.parse(JSON.stringify(e.mem.local));
  out.clear_from_options = await e.send({ type: "clearToken" }, { url: OWN + "options.html", tab: { id: 7, url: OWN + "options.html" } });
  // (снимки local_after_save и local_after_popup взяты выше: хранилище подставного браузера живое)
  // 6. карточка на странице: номер берёт служебный скрипт из адреса вкладки, а не из сообщения; страница должна быть порталом
  e = makeEnv({ local: { server: SERVER, portal: PORTAL, studentPattern: "[?&]id=(\\d+)", pageCard: true, enabled: true }, responses: [{ status: 200, body: { "есть": true, "студент": "77" } }] });
  await e.send({ type: "token", token: TOKEN }, { tab: { url: SERVER + "/x" } });
  out.page_ok = await e.send({ type: "pageStudent", id: "999999" }, { tab: { url: PORTAL + "/student/view?id=77&x=1" } });
  out.page_fetch = e.calls.filter((c) => c.fetch).map((c) => c.fetch);
  out.page_other_site = await e.send({ type: "pageStudent" }, { tab: { url: "https://evil.example/?id=77" } });
  out.page_no_id = await e.send({ type: "pageStudent" }, { tab: { url: PORTAL + "/home" } });
  out.page_internal_sender = await e.send({ type: "pageStudent" }, { id: "чужое-расширение", tab: { url: PORTAL + "/student/view?id=77" } });
  // 7. выключено / не настроено
  e = makeEnv({ local: { server: SERVER, enabled: false } });
  out.api_disabled = await e.send({ type: "api", path: "/api/university/status" });
  e = makeEnv({ local: { enabled: true } });
  out.api_nosetup = await e.send({ type: "api", path: "/api/university/status" });
  process.stdout.write(JSON.stringify(out));
})().catch((err) => { console.error(err && err.stack || String(err)); process.exit(2); });
