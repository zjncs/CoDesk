const { contextBridge, ipcRenderer } = require("electron");

contextBridge.exposeInMainWorld("codeskElectron", {
  setIgnoreMouse: (ignore) => ipcRenderer.send("pet:ignore-mouse", Boolean(ignore)),
  movePetBy: (dx, dy) => ipcRenderer.send("pet:move-by", { dx, dy }),
  togglePanel: () => ipcRenderer.send("pet:toggle-panel"),
  closePanel: () => ipcRenderer.send("panel:close"),
  showContextMenu: () => ipcRenderer.send("pet:context-menu"),
  getBackendToken: () => ipcRenderer.invoke("codesk:backend-token"),
  getBackendUrl: () => ipcRenderer.invoke("codesk:backend-url"),
  openLibrary: () => ipcRenderer.invoke("codesk:open-library"),
  openNotesFolder: () => ipcRenderer.invoke("codesk:open-notes-folder"),
  openMaterialLink: (url) => ipcRenderer.invoke("codesk:open-material-link", url),
  activateApp: (appName) => ipcRenderer.invoke("codesk:activate-app", appName),
  getPetVisible: () => ipcRenderer.invoke("codesk:get-pet-visible"),
  setPetVisible: (visible) => ipcRenderer.invoke("codesk:set-pet-visible", Boolean(visible)),
  getCaptureStatus: () => ipcRenderer.invoke("codesk:capture-status"),
  openScreenSettings: () => ipcRenderer.invoke("codesk:screen-settings"),
  onCaptureStatus: (callback) => ipcRenderer.on("codesk:capture-status", (_, status) => callback(status)),
  onPanelOpen: (callback) => ipcRenderer.on("codesk:panel-open", () => callback()),
  getScreenPermission: () => ipcRenderer.invoke("codesk:screen-permission"),
});
