// Прогон athena_widget.js в node на подставной странице: без браузера, но с настоящим кодом виджета.
// Печатает JSON: что виджет запросил у Афины, как отрисовал и что оставил в разметке.
"use strict";
const fs = require("fs");
const vm = require("vm");

const [,, путь, режим] = process.argv;
const код = fs.readFileSync(путь, "utf8");

class Узел {
  constructor(тег) { this.тег = тег; this.дети = []; this.атрибуты = {}; this.className = ""; this._текст = ""; this.shadow = null; }
  appendChild(д) { this.дети.push(д); return д; }
  removeChild(д) { this.дети = this.дети.filter(х => х !== д); }
  get firstChild() { return this.дети[0] || null; }
  setAttribute(к, з) { this.атрибуты[к] = String(з); }
  getAttribute(к) { return к in this.атрибуты ? this.атрибуты[к] : null; }
  removeAttribute(к) { delete this.атрибуты[к]; }
  set textContent(з) { this._текст = String(з); }
  get textContent() { return this._текст; }
  attachShadow() { this.shadow = new Узел("#shadow"); return this.shadow; }
  get shadowRoot() { return this.shadow; }
  собрать() { return [this._текст].concat(this.дети.map(д => д.собрать())).join(" "); }
  найти(тег, рез = []) { if (this.тег === тег) рез.push(this); this.дети.forEach(д => д.найти(тег, рез)); return рез; }
}
const запросы = [];
const ответ = JSON.parse(process.env.WIDGET_ANSWER || "{}");
const узел = new Узел("div");
узел.атрибуты = JSON.parse(process.env.WIDGET_ATTRS || "{}");
const документ = {
  currentScript: { src: process.env.WIDGET_SCRIPT || "https://athena.test/university/widget.js" },
  readyState: "complete",
  createElement: (тег) => new Узел(тег),
  querySelectorAll: () => [узел],
  addEventListener: () => {},
};
const окружение = {
  document: документ, location: { href: "https://portal.test/page" }, URL, AbortController, console,
  setTimeout: (ф, мс) => 0, clearTimeout: () => {},
  fetch: (адрес, опции) => {
    запросы.push({ адрес, опции: { method: опции.method, credentials: опции.credentials, cache: опции.cache, headers: опции.headers } });
    return Promise.resolve({ status: Number(process.env.WIDGET_CODE || 200), json: () => Promise.resolve(ответ) });
  },
  encodeURIComponent, Math, isFinite, String,
};
окружение.window = окружение;
vm.createContext(окружение);
vm.runInContext(код, окружение, { filename: "athena_widget.js" });
setTimeout(() => {
  const корень = узел.shadow;
  const текст = корень ? корень.собрать() : "";
  const ссылки = корень ? корень.найти("a").map(а => а.атрибуты.href) : [];
  const стили = корень ? корень.найти("style").length : 0;
  console.log(JSON.stringify({ запросы, текст, ссылки, стили, атрибутыУзла: узел.атрибуты, есть_shadow: !!корень }));
}, 50);
