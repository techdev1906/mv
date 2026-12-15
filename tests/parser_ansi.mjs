// Prueba del parser ANSI de terminal.html SIN navegador.
// Extrae el <script> de la página, stubs del DOM y valida procesar()/aplicarCSI().
// Uso: node tests/parser_ansi.mjs   (falla con exit != 0 si algo no cuadra)

import { readFileSync } from "node:fs";

let fallos = 0;
function verificar(cond, mensaje) {
  if (cond) console.log("  ok:", mensaje);
  else { console.error("  FALLO:", mensaje); fallos++; }
}

const html = readFileSync(new URL("../terminal.html", import.meta.url), "utf8");
const script = html.split("<script>")[1].split("</script>")[0];

// ---------------- stubs mínimos de DOM ----------------
function elemento() {
  const el = {
    _hijos: [],
    className: "",
    dataset: {},
    get lastChild() { return this._hijos[this._hijos.length - 1] || null; },
    get firstChild() { return this._hijos[0] || null; },
    get childElementCount() { return this._hijos.length; },
    appendChild(h) { this._hijos.push(h); return h; },
    removeChild(h) {
      const i = this._hijos.indexOf(h);
      if (i >= 0) this._hijos.splice(i, 1);
      return h;
    },
    addEventListener() {}, focus() {}, setSelectionRange() {},
    _texto: "",
  };
  Object.defineProperty(el, "textContent", {
    get() {
      if (this._hijos.length) return this._hijos.map((h) => h.textContent).join("");
      return this._texto;
    },
    set(v) { this._hijos = []; this._texto = String(v); },
  });
  return el;
}

const porId = {};
globalThis.document = {
  getElementById: (id) => (porId[id] ??= elemento()),
  createElement: () => elemento(),
  querySelectorAll: () => [],
  addEventListener() {},
  body: { addEventListener() {} },
};
globalThis.window = { addEventListener() {} };
globalThis.location = { protocol: "https:", host: "ejemplo" };
try { globalThis.navigator = {}; } catch { /* node >=21 lo define solo lectura */ }
globalThis.setInterval = () => 0;
globalThis.setTimeout = () => 0;
globalThis.clearTimeout = () => {};
globalThis.fetch = () => Promise.reject(new Error("sin red en pruebas"));
// Node >= 21 trae WebSocket nativo: stub para que conectar() falle en silencio
globalThis.WebSocket = class {
  constructor() { throw new Error("sin WebSocket en pruebas"); }
};

// ---------------- cargar el script de la página ----------------
const api = new Function(
  script + "\nreturn { procesar, aplicarCSI, pantalla, estilos, limpiarPantalla };"
)();
const pantalla = api.pantalla;
api.limpiarPantalla();

function lineas() {
  return pantalla._hijos.filter((l) => l._hijos.length);
}
function ultimaLinea() {
  const ls = lineas();
  return ls[ls.length - 1];
}
function textoUltima() {
  const l = ultimaLinea();
  return l ? l.textContent : "";
}

// ---------------- pruebas ----------------
console.log("Parser ANSI de terminal.html:");

// 1) SGR con varios parámetros: color + negrita (regresión del bug CSI)
api.procesar("\x1b[1;32mVERDE");
const l1 = ultimaLinea();
verificar(l1._hijos[0].className === "c2 negrita", "SGR 1;32 → clase c2 negrita");
verificar(l1._hijos[0].textContent === "VERDE", "texto del span preservado");

// 2) reset
api.procesar("\x1b[0mPLANO");
verificar(textoUltima().endsWith("PLANO"), "reset SGR y texto plano");

// 3) secuencias privadas CSI (?2004h de bracketed paste): sin basura
api.limpiarPantalla();
api.procesar("\x1b[?2004hLIMPIO");
verificar(textoUltima() === "LIMPIO", "CSI con '?' no deja basura");

// 4) OSC con BEL: solo el texto visible
api.limpiarPantalla();
api.procesar("\x1b]0;z@mv:~\x07OK");
verificar(textoUltima() === "OK", "OSC (título) se salta por completo");

// 5) OSC con ST (ESC \)
api.limpiarPantalla();
api.procesar("\x1b]2;t\x1b\\SI");
verificar(textoUltima() === "SI", "OSC con terminador ST se salta");

// 6) \r sobrescribe la línea (barras de progreso)
api.limpiarPantalla();
api.procesar("descargando 10%\rdescargando 99%");
verificar(textoUltima() === "descargando 99%", "\\r reemplaza la línea");

// 7) \b borra el último carácter
api.limpiarPantalla();
api.procesar("abcd\bX");
verificar(textoUltima() === "abcX", "\\b borra un carácter");

// 8) limpiar pantalla (ESC[2J)
api.limpiarPantalla();
api.procesar("viejo\x1b[2Jnuevo");
verificar(textoUltima() === "nuevo", "ESC[2J limpia la pantalla");

// 9) borrar línea (ESC[K)
api.limpiarPantalla();
api.procesar("abc\x1b[KX");
verificar(textoUltima() === "X", "ESC[K borra la línea");

// 10) TAB se expande
api.limpiarPantalla();
api.procesar("a\tb");
verificar(textoUltima() === "a    b", "TAB se expande a espacios");

// 11) varias líneas con \n
api.limpiarPantalla();
api.procesar("uno\ndos\ntres");
verificar(lineas().length === 3 && lineas()[2].textContent === "tres",
  "\\n crea líneas nuevas");

// 12) salida real de bash: prompt coloreado + comando
api.limpiarPantalla();
api.procesar("\x1b[?2004h\x1b[32mz@mv\x1b[0m:\x1b[34m/var\x1b[0m$ echo HI\nHI\n");
const todo = lineas().map((l) => l.textContent).join("\n");
verificar(/z@mv:\/var\$ echo HI/.test(todo), "prompt coloreado se renderiza limpio");
verificar(todo.includes("\nHI"), "salida del comando en su línea");

// 13) colores 256 ignorados con gracia (38;5;N)
api.limpiarPantalla();
api.procesar("\x1b[38;5;196mROJO256");
verificar(textoUltima() === "ROJO256", "color 256 no rompe el render");

// 14) clase del span con color de fondo
api.limpiarPantalla();
api.procesar("\x1b[41mFONDO");
verificar(ultimaLinea()._hijos[0].className.includes("bg1"), "color de fondo aplicado");

if (fallos) {
  console.error(`\n${fallos} comprobaciones fallaron`);
  process.exit(1);
}
console.log("\nParser ANSI: TODAS las comprobaciones OK");
