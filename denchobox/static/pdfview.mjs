// PDF を pdf.js（同梱）で描画する。ブラウザ内蔵ビューアが無い環境（スマホ・一部の閉域端末）でも同じ表示にするため。
// 使い方: <div class="pdfview" data-src="..." data-fallback="..."></div>
const base = new URL('./vendor/pdfjs/', import.meta.url).href;
let lib;
async function load() {
  if (!lib) {
    lib = await import(base + 'pdf.min.mjs');
    lib.GlobalWorkerOptions.workerSrc = base + 'pdf.worker.min.mjs';
  }
  return lib;
}

async function render(el) {
  const src = el.dataset.src;
  try {
    const pdfjs = await load();
    const doc = await pdfjs.getDocument({ url: src, cMapUrl: base + 'cmaps/', cMapPacked: true,
                                         standardFontDataUrl: base + 'standard_fonts/', isEvalSupported: false }).promise;
    el.innerHTML = '';
    const bar = document.createElement('div');
    bar.className = 'pdfview-bar';
    bar.textContent = `${doc.numPages} ページ`;
    el.appendChild(bar);
    const width = Math.max(320, el.clientWidth - 24);
    for (let i = 1; i <= Math.min(doc.numPages, 50); i++) {
      const page = await doc.getPage(i);
      const vp1 = page.getViewport({ scale: 1 });
      const scale = width / vp1.width;
      const ratio = window.devicePixelRatio || 1;
      const vp = page.getViewport({ scale: scale * ratio });
      const c = document.createElement('canvas');
      c.width = vp.width; c.height = vp.height;
      c.style.width = (vp.width / ratio) + 'px';
      c.className = 'pdfview-page';
      el.appendChild(c);
      await page.render({ canvasContext: c.getContext('2d'), viewport: vp }).promise;
    }
    if (doc.numPages > 50) {
      const more = document.createElement('div');
      more.className = 'pdfview-bar';
      more.textContent = '51ページ目以降は「ダウンロード」で確認してください。';
      el.appendChild(more);
    }
  } catch (e) {
    console.warn('pdf.js で表示できませんでした', e);
    el.innerHTML = `<iframe src="${src}" title="原本" style="width:100%;height:72vh;border:0;background:#fff"></iframe>`;
  }
}

document.querySelectorAll('.pdfview').forEach(render);
