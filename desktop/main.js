// BuscaTorrent ES — envoltorio de escritorio (Electron).
// Arranca el backend Python (server.py) en un puerto libre y lo muestra en una ventana nativa.
const { app, BrowserWindow, shell, Menu, dialog } = require("electron");
const { spawn } = require("child_process");
const net = require("net");
const path = require("path");
const http = require("http");
const fs = require("fs");

let server = null;
let win = null;

// En la AppImage los archivos van en resources/app; en desarrollo, en la carpeta padre.
function appDir() {
  const packed = path.join(process.resourcesPath || "", "app", "server.py");
  return fs.existsSync(packed) ? path.dirname(packed) : path.join(__dirname, "..");
}

function freePort() {
  return new Promise((resolve, reject) => {
    const s = net.createServer();
    s.listen(0, "127.0.0.1", () => {
      const { port } = s.address();
      s.close(() => resolve(port));
    });
    s.on("error", reject);
  });
}

function waitReady(port, tries = 60) {
  return new Promise((resolve, reject) => {
    const attempt = (n) => {
      http.get({ host: "127.0.0.1", port, path: "/" }, (res) => {
        res.resume();
        resolve();
      }).on("error", () => (n > 0 ? setTimeout(() => attempt(n - 1), 100) : reject(new Error("El servidor no arrancó"))));
    };
    attempt(tries);
  });
}

async function startServer() {
  const port = await freePort();
  const py = process.platform === "win32" ? "python" : "python3";
  server = spawn(py, [path.join(appDir(), "server.py"), String(port)], { stdio: ["ignore", "inherit", "inherit"] });
  server.on("error", (e) => {
    dialog.showErrorBox("BuscaTorrent ES", "No se pudo ejecutar Python 3.\nInstálalo con:  sudo apt install python3\n\n" + e.message);
    app.quit();
  });
  await waitReady(port);
  return port;
}

function createWindow(port) {
  win = new BrowserWindow({
    width: 1200,
    height: 820,
    minWidth: 600,
    minHeight: 500,
    title: "BuscaTorrent ES",
    backgroundColor: "#0f1115",
    icon: path.join(__dirname, "icon.png"),
    autoHideMenuBar: true,
    webPreferences: { contextIsolation: true, nodeIntegration: false, sandbox: true },
  });

  const local = `http://127.0.0.1:${port}`;
  win.loadURL(local + "/");

  // Magnets y enlaces externos -> sistema (cliente torrent / navegador)
  const external = (url) => {
    if (url.startsWith("magnet:") || url.startsWith("http")) shell.openExternal(url);
  };
  win.webContents.setWindowOpenHandler(({ url }) => {
    external(url);
    return { action: "deny" };
  });
  win.webContents.on("will-navigate", (e, url) => {
    if (!url.startsWith(local)) {
      e.preventDefault();
      external(url);
    }
  });

  // Menú contextual básico (copiar/pegar)
  win.webContents.on("context-menu", (_e, p) => {
    const items = [];
    if (p.isEditable) items.push({ role: "cut", label: "Cortar" }, { role: "copy", label: "Copiar" }, { role: "paste", label: "Pegar" });
    else if (p.selectionText) items.push({ role: "copy", label: "Copiar" });
    if (p.linkURL && p.linkURL.startsWith("magnet:"))
      items.push({ label: "Copiar enlace magnet", click: () => require("electron").clipboard.writeText(p.linkURL) });
    if (items.length) Menu.buildFromTemplate(items).popup();
  });
}

const gotLock = app.requestSingleInstanceLock();
if (!gotLock) {
  app.quit();
} else {
  app.on("second-instance", () => {
    if (win) {
      if (win.isMinimized()) win.restore();
      win.focus();
    }
  });

  app.whenReady().then(async () => {
    Menu.setApplicationMenu(
      Menu.buildFromTemplate([
        {
          label: "Ver",
          submenu: [
            { role: "reload", label: "Recargar" },
            { role: "zoomIn", label: "Ampliar" },
            { role: "zoomOut", label: "Reducir" },
            { role: "resetZoom", label: "Tamaño normal" },
            { role: "togglefullscreen", label: "Pantalla completa" },
            { role: "toggleDevTools", label: "Herramientas de desarrollo" },
          ],
        },
        { role: "quit", label: "Salir" },
      ])
    );
    try {
      createWindow(await startServer());
    } catch (e) {
      dialog.showErrorBox("BuscaTorrent ES", e.message);
      app.quit();
    }
  });

  app.on("window-all-closed", () => app.quit());
  app.on("will-quit", () => server && server.kill());
}
