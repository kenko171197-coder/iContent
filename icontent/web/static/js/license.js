/* Bản quyền: màn Kích hoạt (bản cài khóa bản quyền chưa có giấy phép hợp lệ) và mục Bản quyền trong Cài đặt.
   Key dạng S566-XXXX-XXXX-XXXX-XXXX do người bán tạo, kích hoạt qua máy chủ chung với Lớp Học Đố Vui. */
import { S, api, busy, el, icon, toast } from './core.js';

const fmtDate = (iso) => (iso ? new Date(iso).toLocaleDateString('vi-VN') : '');
const fmtTime = (iso) => (iso ? new Date(iso).toLocaleString('vi-VN', { hour12: false, hour: '2-digit', minute: '2-digit', day: '2-digit', month: '2-digit', year: 'numeric' }) : '');

function keyBox(st, onDone) {
  const inp = el('input', {
    class: 'input lic-key', type: 'text', maxlength: 40, spellcheck: 'false', autocomplete: 'off',
    placeholder: (st && st.key_format) || 'S566-XXXX-XXXX-XXXX-XXXX', 'aria-label': 'Key bản quyền',
  });
  if (st && st.key_full) inp.value = st.key_full;      // hết hạn: điền sẵn key cũ, người bán gia hạn xong chỉ cần bấm Kích hoạt
  const out = el('div', { class: 'ob-out', hidden: true });
  const paste = el('button', {
    class: 'btn', onclick: async () => {
      try { inp.value = (await navigator.clipboard.readText()).trim(); } catch (_) { inp.focus(); toast('Bấm vào ô rồi nhấn Ctrl+V để dán', 'info'); }
    },
  }, icon('paste'), 'Dán');
  const go = el('button', {
    class: 'btn btn-primary', onclick: () => busy(go, async () => {
      out.hidden = false;
      out.className = 'ob-out';
      out.replaceChildren(el('span', { text: 'Đang kích hoạt...' }));
      try {
        const r = await api('POST', '/api/license', { key: inp.value });
        out.className = 'ob-out ok';
        out.replaceChildren(icon('check'), el('span', { text: r.detail }));
        S.license = r;
        onDone(r);
      } catch (e) {
        out.className = 'ob-out err';
        out.replaceChildren(icon('alert'), el('span', { text: e.message }));
      }
    }),
  }, icon('key'), 'Kích hoạt');
  inp.addEventListener('keydown', (e) => { if (e.key === 'Enter') { e.preventDefault(); go.click(); } });
  return { root: el('div', { class: 'lic-keybox' }, el('label', { class: 'small dim', text: 'KEY BẢN QUYỀN' }), inp, el('div', { class: 'lic-keyrow' }, paste, go), out), inp };
}

function contactLine(st, text) {
  return st.contact ? el('div', { class: 'small' }, text || 'Liên hệ người bán: ', el('b', { text: st.contact })) : '';
}

/** Màn Kích hoạt phủ toàn bộ cửa sổ. Gọi lại khi đang hiện thì chỉ cập nhật lời nhắn. */
export function showLicenseGate(st) {
  const old = document.querySelector('.lic-gate');
  if (old) { const m = old.querySelector('.lic-why'); if (m && st.reason !== 'none') { m.hidden = false; m.lastChild.textContent = st.message; } return; }
  const kb = keyBox(st, () => { setTimeout(() => location.reload(), 1200); });
  const why = el('div', { class: 'ob-out err lic-why', hidden: st.reason === 'none' }, icon('alert'), el('span', { text: st.message }));
  const gate = el('div', { class: 'lic-gate', role: 'dialog', 'aria-modal': 'true', 'aria-label': 'Kích hoạt Studio566' },
    el('div', { class: 'lic-card' },
      el('div', { class: 'lic-head' }, el('img', { src: '/static/icon.png', alt: '', class: 'lic-logo' }),
        el('div', {}, el('h1', { text: st.reason === 'expired' ? 'Gia hạn Studio566' : 'Kích hoạt Studio566' }),
          el('p', { class: 'dim', text: 'Nhập key bản quyền để bắt đầu sử dụng.' }))),
      why,
      kb.root,
      contactLine(st, 'Chưa có key? Liên hệ người bán: '),
      el('p', { class: 'small dim', text: 'Cần có mạng lúc kích hoạt; sau đó Studio566 chạy được cả khi mất mạng. Mỗi key dùng cho một máy, muốn đổi máy hãy liên hệ người bán. Cài lại hay cập nhật bản mới trên cùng máy không phải nhập lại key.' }),
      el('p', { class: 'small dim', text: `Mã máy: ${st.machine || ''}` })));
  document.body.append(gate);
  setTimeout(() => kb.inp.focus(), 80);
}

/** Mục Bản quyền trong Cài đặt: key đang dùng, còn hạn bao lâu, nhập key mới. Bản chạy từ mã nguồn (không khóa) thì không hiện. */
export function licensePanel(st) {
  if (!st || !st.enforced) return null;
  const kb = keyBox(st, (r) => { paint(r); kb.inp.value = ''; });
  const info = el('div', { class: 'lic-info' });
  function paint(s) {
    const left = s.days_left;
    info.replaceChildren(
      el('div', { class: 'lic-status ' + (s.licensed ? (left != null && left <= 7 ? 'warn' : 'ok') : 'bad') },
        icon(s.licensed ? 'check' : 'alert'),
        el('b', { text: s.licensed ? (s.lifetime ? 'Đã kích hoạt, dùng vĩnh viễn' : `Đã kích hoạt, hết hạn ${fmtTime(s.expires)} (còn ${left} ngày)`) : s.message })),
      s.key ? el('div', { class: 'small dim', text: `Key: ${s.key}${s.plan ? ' · gói ' + s.plan : ''} · mã máy ${s.machine}` }) : '',
      contactLine(s, 'Gia hạn, đổi máy: liên hệ người bán '));
  }
  paint(st);
  return el('div', { class: 'lic-panel' }, info,
    el('div', { class: 'small dim', text: 'Người bán đã gia hạn thì Studio566 tự nhận trong vòng 30 phút. Đổi sang key khác thì nhập ở đây:' }), kb.root);
}

/** Dòng nhắc gia hạn ở Trang chủ khi còn ít ngày. */
export function renewBanner(st) {
  if (!st || !st.enforced || !st.licensed || st.days_left == null || st.days_left > 7) return null;
  return el('div', { class: 'lic-banner' }, icon('clock'),
    el('span', { class: 'lic-banner-t' }, el('b', { text: `Bản quyền Studio566 còn ${st.days_left} ngày` }),
      ` (hết hạn ${fmtDate(st.expires)}). Liên hệ người bán${st.contact ? ' (' + st.contact + ')' : ''} để gia hạn sớm, tránh bị gián đoạn.`),
    el('a', { class: 'btn btn-sm btn-ghost', href: '#/settings' }, 'Xem bản quyền'));
}
