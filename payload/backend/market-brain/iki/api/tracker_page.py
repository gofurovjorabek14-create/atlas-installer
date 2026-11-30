# -*- coding: utf-8 -*-
"""Страница трекера — то, что открывает водитель на своём телефоне.

Отдельный файл и намеренно голая вёрстка. Это не «ещё один экран
платформы»: её открывают в кабине, на морозе, одной рукой, на связи,
которая то есть, то нет. Поэтому здесь нет ни одного внешнего файла, ни
одной картинки и ни одной библиотеки — страница целиком помещается в
несколько килобайт и открывается на любом телефоне, включая старый.

Два решения, которые стоит объяснить.

ПОЧЕМУ БРАУЗЕР, А НЕ ПРИЛОЖЕНИЕ. Приложение надо где-то опубликовать,
подписать, обновлять и заставить водителя установить. Ссылка открывается
за секунду и работает у всех сразу. Цена решения — ограничение ниже.

ПРО HTTPS. Браузер отдаёт геолокацию только на защищённом соединении:
http://192.168.x.x её не получит, это правило самих браузеров, а не
недоработка платформы. Поэтому страница проверяет это ПЕРВЫМ делом и,
если соединение незащищено, говорит об этом прямо и предлагает выход,
вместо того чтобы бесконечно показывать «определяю координаты…».
"""

from __future__ import annotations


def tracker_page() -> str:
    """HTML страницы трекера."""
    return """<!doctype html>
<html lang="ru"><head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<title>Атлас · передача маршрута</title>
<style>
:root{--bg:#0e1512;--fg:#dfe9e4;--dim:#7d918a;--ok:#31c48d;--warn:#f0a04b;
      --crit:#e5484d;--line:#23302b;--card:#131d19}
*{box-sizing:border-box;-webkit-tap-highlight-color:transparent}
body{margin:0;background:var(--bg);color:var(--fg);
     font:16px/1.5 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif;
     padding:16px;padding-bottom:env(safe-area-inset-bottom)}
h1{font-size:18px;margin:0 0 4px}
.sub{color:var(--dim);font-size:13px;margin-bottom:16px}
.card{background:var(--card);border:1px solid var(--line);border-radius:12px;
      padding:14px;margin-bottom:12px}
label{display:block;font-size:12px;color:var(--dim);margin-bottom:6px;
      text-transform:uppercase;letter-spacing:.04em}
select,input{width:100%;padding:12px;font-size:16px;background:#0b110f;
             color:var(--fg);border:1px solid var(--line);border-radius:8px}
button{width:100%;padding:16px;font-size:17px;font-weight:600;border:0;
       border-radius:10px;background:var(--ok);color:#05130d;margin-top:12px}
button.stop{background:var(--crit);color:#fff}
button:disabled{opacity:.45}
.big{font-size:15px;font-weight:600;margin-bottom:2px}
.row{display:flex;justify-content:space-between;padding:7px 0;
     border-bottom:1px solid var(--line);font-size:14px}
.row:last-child{border-bottom:0}
.row span:first-child{color:var(--dim)}
.mono{font-family:ui-monospace,Menlo,Consolas,monospace;font-size:13px}
.dot{display:inline-block;width:9px;height:9px;border-radius:50%;
     background:var(--dim);margin-right:7px;vertical-align:middle}
.dot.on{background:var(--ok);animation:p 2s infinite}
.dot.err{background:var(--crit)}
@keyframes p{50%{opacity:.25}}
.err{color:var(--crit)} .warn{color:var(--warn)} .ok{color:var(--ok)}
.note{font-size:13px;color:var(--dim);line-height:1.5}
code{background:#0b110f;padding:2px 5px;border-radius:4px;font-size:12px}
</style></head><body>

<h1>Передача маршрута</h1>
<div class="sub">Атлас · контроль поставок</div>

<div id="блок-небезопасно" class="card" style="display:none;border-color:var(--crit)">
  <div class="big err">Телефон не отдаст координаты</div>
  <div class="note" style="margin-top:8px">
    Браузеры выдают местоположение только на защищённом соединении (https).
    Сейчас страница открыта по <code id="схема"></code> — это правило самого
    браузера, платформа его обойти не может.<br><br>
    <b>Что делать:</b> откройте эту же страницу по адресу
    <code id="совет-адрес"></code>, либо попросите администратора запустить
    Атлас с ключом <code>ATLAS_HTTPS=1</code> — он поднимет защищённое
    соединение сам.
  </div>
</div>

<div class="card" id="блок-рейс">
  <label for="рейс">Какой груз везёте</label>
  <select id="рейс"><option value="">загружаю список…</option></select>
  <button id="кнопка" disabled>Начать передачу</button>
</div>

<div class="card" id="блок-статус" style="display:none">
  <div class="big"><span class="dot" id="точка"></span><span id="состояние">остановлено</span></div>
  <div class="row"><span>Отправлено точек</span><span id="счёт" class="mono">0</span></div>
  <div class="row"><span>Последняя</span><span id="последняя" class="mono">—</span></div>
  <div class="row"><span>Координаты</span><span id="коорд" class="mono">—</span></div>
  <div class="row"><span>Точность</span><span id="точность" class="mono">—</span></div>
  <div class="row"><span>Не ушло (копится)</span><span id="очередь" class="mono">0</span></div>
</div>

<div class="card note">
  Экран можно гасить — передача продолжается, пока вкладка открыта.
  Если связь пропадёт, точки копятся в телефоне и уйдут сами, когда сеть
  вернётся. Передаются только координаты, время и заряд — ничего больше.
</div>

<script>
var РЕЙС="", идёт=false, счёт=0, следим=null, очередь=[], таймер=null;
var $=function(i){return document.getElementById(i)};

/* Проверка первым делом: без защищённого соединения geolocation не
   работает нигде, и честнее сказать это сразу, чем крутить «определяю…» */
if(!window.isSecureContext){
  $("схема").textContent=location.protocol.replace(":","");
  $("совет-адрес").textContent="https://"+location.host+"/track";
  $("блок-небезопасно").style.display="";
  $("блок-рейс").style.display="none";
}

fetch("/api/track/state").then(function(r){return r.json()}).then(function(j){
  var s=$("рейс"), список=(j["рейсы"]||[]).filter(function(x){
    return x["status"]!=="прибыл"});
  if(!список.length){
    s.innerHTML='<option value="">рейсов нет — создайте в Атласе</option>';
    return;
  }
  s.innerHTML=список.map(function(x){
    return '<option value="'+x["shipment_id"]+'">'+
      (x["title"]||x["shipment_id"])+"</option>"}).join("");
  $("кнопка").disabled=false;
}).catch(function(){
  $("рейс").innerHTML='<option value="">нет связи с Атласом</option>';
});

function отметка(t){
  var d=new Date(t*1000);
  return ("0"+d.getHours()).slice(-2)+":"+("0"+d.getMinutes()).slice(-2)+
         ":"+("0"+d.getSeconds()).slice(-2);
}

/* Точки не выбрасываются при обрыве связи: в дороге сеть пропадает
   постоянно, и потерянный кусок трека — это дыра ровно там, где чаще
   всего и случается неладное. Копим и досылаем. */
function отправить(точка){
  очередь.push(точка);
  $("очередь").textContent=очередь.length;
  разгрузить();
}
function разгрузить(){
  if(!очередь.length) return;
  var пачка=очередь.slice(0,20);
  Promise.all(пачка.map(function(t){
    return fetch("/api/track/ping",{method:"POST",
      headers:{"Content-Type":"application/json"},body:JSON.stringify(t)})
      .then(function(r){return r.ok})
  })).then(function(итоги){
    var ушло=itogo(итоги);
    очередь=очередь.slice(ушло);
    счёт+=ушло;
    $("счёт").textContent=счёт;
    $("очередь").textContent=очередь.length;
    if(ушло){ $("последняя").textContent=отметка(Date.now()/1000);
              $("точка").className="dot on";
              $("состояние").textContent="передаётся"; }
  }).catch(function(){
    $("точка").className="dot err";
    $("состояние").textContent="нет связи — точки копятся";
  });
}
function itogo(a){var n=0;for(var i=0;i<a.length;i++){if(!a[i])break;n++}return n}

function батарея(готово){
  if(navigator.getBattery) navigator.getBattery().then(function(b){
    готово(Math.round(b.level*100))}).catch(function(){готово(null)});
  else готово(null);
}

$("кнопка").onclick=function(){
  if(idle()) return старт();
  стоп();
};
function idle(){return !идёт}

function старт(){
  РЕЙС=$("рейс").value;
  if(!РЕЙС) return;
  if(!navigator.geolocation){
    alert("Этот браузер не умеет определять местоположение.");
    return;
  }
  идёт=true;
  $("кнопка").textContent="Остановить передачу";
  $("кнопка").className="stop";
  $("блок-статус").style.display="";
  $("состояние").textContent="жду первую точку";
  $("точка").className="dot on";
  следим=navigator.geolocation.watchPosition(function(поз){
    var c=поз.coords;
    $("коорд").textContent=c.latitude.toFixed(5)+", "+c.longitude.toFixed(5);
    $("точность").textContent=Math.round(c.accuracy)+" м";
    батарея(function(заряд){
      отправить({shipment_id:РЕЙС,lat:c.latitude,lon:c.longitude,
                 accuracy_m:c.accuracy,
                 /* время СЪЁМКИ: точка могла пролежать в очереди час, пока
                    не было сети, и лечь временем отправки она не должна */
                 ts:(поз.timestamp||Date.now())/1000,
                 speed_kmh:(c.speed!=null&&c.speed>=0)?c.speed*3.6:null,
                 battery:заряд,device:"телефон"});
    });
  },function(ош){
    $("точка").className="dot err";
    $("состояние").textContent=({1:"вы запретили доступ к местоположению",
      2:"спутники недоступны",3:"не успели определить"})[ош.code]||"ошибка GPS";
  },{enableHighAccuracy:true,maximumAge:5000,timeout:20000});
  // досылаем накопленное, даже когда телефон стоит и новых точек нет
  таймер=setInterval(разгрузить,15000);
}

function стоп(){
  идёт=false;
  if(следим!=null) navigator.geolocation.clearWatch(следим);
  if(таймер) clearInterval(таймер);
  $("кнопка").textContent="Начать передачу";
  $("кнопка").className="";
  $("точка").className="dot";
  $("состояние").textContent=очередь.length
    ? "остановлено, не ушло точек: "+очередь.length : "остановлено";
}

/* Возврат на вкладку — сразу пробуем досдать накопленное, не дожидаясь
   очередного тика: водитель открыл телефон именно затем, чтобы проверить. */
document.addEventListener("visibilitychange",function(){
  if(!document.hidden && идёт) разгрузить();
});
</script></body></html>"""


__all__ = ["tracker_page"]
