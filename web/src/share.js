// Sharing a class or a lesson: the invitation link, a WhatsApp message and a QR code.
// Everything here runs in the browser. The invitation is never sent to a third party,
// and the QR code is drawn locally, so no outside service sees it.
import qrcode from './vendor/qrcode.mjs';

// The invitation stays in the part of the address after "#", which browsers do not send to a server.
export function inviteUrl(base, token, lessonId = '') {
  const params = [`token=${encodeURIComponent(token)}`];
  if (lessonId) params.push(`lesson=${encodeURIComponent(lessonId)}`);
  return `${base}#${params.join('&')}`;
}

export function shareMessage({ classTitle, lessonTitle = '', url }) {
  const lead = lessonTitle
    ? `Join "${classTitle}" on Lectio and open the lesson "${lessonTitle}". Record lectures, read the notes and study together:`
    : `Join "${classTitle}" on Lectio. Record lectures, read the shared notes and study together:`;
  return `${lead} ${url}`;
}

export function whatsappUrl(message) {
  return `https://wa.me/?text=${encodeURIComponent(message)}`;
}

// Reads a link out of what a person pasted: the whole link, or just the token.
export function parseInvite(value) {
  const text = String(value || '').trim();
  const hash = text.includes('#') ? text.slice(text.indexOf('#') + 1) : '';
  if (hash) {
    const params = new URLSearchParams(hash);
    const token = params.get('token');
    if (token) return { token, lessonId: params.get('lesson') || '' };
  }
  return { token: text, lessonId: '' };
}

const QUIET = 4; // modules of empty border, as the QR standard asks

export function qrMatrix(text) {
  const qr = qrcode(0, 'M');
  qr.addData(text, 'Byte');
  qr.make();
  const size = qr.getModuleCount();
  const cells = [];
  for (let row = 0; row < size; row += 1) {
    const line = [];
    for (let col = 0; col < size; col += 1) line.push(qr.isDark(row, col));
    cells.push(line);
  }
  return { size, cells };
}

// Black on white always, whatever the page theme, so phone cameras can read it.
export function qrSvg(text, pixels = 240) {
  const { size, cells } = qrMatrix(text);
  const total = size + QUIET * 2;
  let path = '';
  for (let row = 0; row < size; row += 1) {
    let col = 0;
    while (col < size) {
      if (!cells[row][col]) { col += 1; continue; }
      let end = col;
      while (end < size && cells[row][end]) end += 1;
      path += `M${col + QUIET} ${row + QUIET}h${end - col}v1h${col - end}z`;
      col = end;
    }
  }
  return `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 ${total} ${total}" width="${pixels}" height="${pixels}" shape-rendering="crispEdges" focusable="false" aria-hidden="true"><rect width="${total}" height="${total}" fill="#ffffff"/><path d="${path}" fill="#000000"/></svg>`;
}

export function qrPngBlob(text, pixels = 1024) {
  const { size, cells } = qrMatrix(text);
  const total = size + QUIET * 2;
  const scale = Math.max(1, Math.floor(pixels / total));
  const canvas = document.createElement('canvas');
  canvas.width = canvas.height = total * scale;
  const ctx = canvas.getContext('2d');
  ctx.fillStyle = '#ffffff';
  ctx.fillRect(0, 0, canvas.width, canvas.height);
  ctx.fillStyle = '#000000';
  for (let row = 0; row < size; row += 1) {
    for (let col = 0; col < size; col += 1) {
      if (cells[row][col]) ctx.fillRect((col + QUIET) * scale, (row + QUIET) * scale, scale, scale);
    }
  }
  return new Promise((resolve, reject) => canvas.toBlob((blob) => (blob ? resolve(blob) : reject(new Error('The image could not be made.'))), 'image/png'));
}
