export async function downloadPDF(url, headers) {
  const response = await fetch(url, {headers, cache: 'no-store', redirect: 'error'});
  const contentType = response.headers.get('Content-Type') || '';
  if (!response.ok) {
    let message = 'PDF 导出失败，请稍后重试。';
    if (contentType.startsWith('application/json')) message = (await response.json()).error || message;
    else if (response.status === 503 && contentType.startsWith('text/plain')) message = await response.text();
    throw Object.assign(new Error(message), {status: response.status});
  }
  if (!contentType.startsWith('application/pdf')) throw Error('服务器未返回 PDF 文件。');
  const link = document.createElement('a');
  const name = /filename="([a-zA-Z0-9-]+\.pdf)"/.exec(response.headers.get('Content-Disposition') || '');
  const href = URL.createObjectURL(await response.blob());
  link.href = href;
  link.download = name?.[1] || 'learning-report.pdf';
  link.click();
  setTimeout(() => URL.revokeObjectURL(href), 1000);
}
