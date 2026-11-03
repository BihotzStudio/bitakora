const { contextBridge, ipcRenderer } = require('electron');

contextBridge.exposeInMainWorld('widget', {
  onState: (cb) => ipcRenderer.on('widget-state', (_e, s) => cb(s)),
  act: (action) => ipcRenderer.invoke('widget-action', action),
});
