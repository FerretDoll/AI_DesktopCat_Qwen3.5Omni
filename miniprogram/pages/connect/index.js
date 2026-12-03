const WORKBENCH = 'http://127.0.0.1:8081/?tab=hardware#usbPortSelect';

Page({
  data: {url: '', localDebug: false},
  onLoad() {
    const localDebug = wx.getDeviceInfo?.().platform === 'devtools';
    this.setData({localDebug});
    this.openWorkbench();
  },
  openWorkbench() {
    if (this.data.localDebug) this.setData({url: WORKBENCH});
  },
  handleLoadError() { this.setData({url: ''}); },
});
