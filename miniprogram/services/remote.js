const DOMAIN = /^(https:\/\/[a-z\d](?:[a-z\d-]*[a-z\d])?(?:\.[a-z\d](?:[a-z\d-]*[a-z\d])?)+(?::\d{1,5})?)\/?$/i;
const TOKEN = /^[A-Za-z0-9_-]{43}$/;

function connection(origin, token) {
  const match = DOMAIN.exec(origin.trim());
  if (!match || !TOKEN.test(token.trim())) throw Error('请填写 HTTPS 站点地址和 43 位连接密钥。');
  const url = match[1];
  const key = token.trim();
  const request = (path = '', data) => new Promise((resolve, reject) => {
    wx.request({
      url: url + '/api/portal' + path,
      method: data ? 'POST' : 'GET',
      header: {Authorization: 'Bearer ' + key, 'content-type': 'application/json'},
      data,
      success(result) {
        if (result.statusCode === 200 && result.data && typeof result.data === 'object') {
          resolve(result.data);
        } else {
          const error = Error(result.data && result.data.error || '服务请求失败');
          error.status = result.statusCode;
          if (result.statusCode === 409) error.current = result.data?.current;
          reject(error);
        }
      },
      fail() { reject(Error('暂时无法连接，请检查网络和已登记的站点地址。')); },
    });
  });
  request.openReport = query => new Promise((resolve, reject) => {
    wx.downloadFile({
      url: url + '/api/portal/report.pdf?' + query,
      header: {Authorization: 'Bearer ' + key},
      success(result) {
        if (result.statusCode !== 200 || !result.tempFilePath) {
          const message = result.statusCode === 503 ? '服务器的 PDF 组件或字体尚未就绪。' : 'PDF 下载失败，请重新查看报告。';
          reject(Object.assign(Error(message), {status: result.statusCode}));
          return;
        }
        wx.openDocument({filePath: result.tempFilePath, fileType: 'pdf', showMenu: true,
          success: resolve, fail: () => reject(Error('无法打开这份 PDF。'))});
      },
      fail() { reject(Error('暂时无法下载 PDF，请检查网络。')); },
    });
  });
  return request;
}

module.exports = {connection};
