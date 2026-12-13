// Two small, deterministic SVG rain tiles are shared by all visible storm scenes.
// Only CSS transforms animate. Weather data and the underlying rain image stay put.
const motion = matchMedia('(prefers-reduced-motion: reduce)');
let enabled = !motion.matches;
let overridden = false;
let installed = false;

function rainField(width, height, count, seed, close) {
  let state = seed;
  const random = () => (state = (Math.imul(state, 1664525) + 1013904223) >>> 0) / 4294967296;
  const groups = Array.from({length:6}, () => []);
  for (let n = 0; n < count; n++) {
    const x = (random() * width).toFixed(1), y = Math.floor(random() * height);
    const length = Math.floor((close ? 9 : 4) + random() * (close ? 24 : 13));
    const group = groups[Math.floor(random() * groups.length)];
    const line = top => group.push(`M${x} ${top}v${length}`);
    line(y);
    if (y + length > height) line(y - height);
  }
  const paths = groups.map((segments,i) =>
    `<path opacity="${(.18 + i * .12).toFixed(2)}" stroke-width="${((close ? .58 : .4) + i * .077).toFixed(2)}" d="${segments.join('')}"/>`
  ).join('');
  const tile = `<svg xmlns="http://www.w3.org/2000/svg" width="${width}" height="${height}" viewBox="0 0 ${width} ${height}">
    <g stroke="#e0edff" stroke-linecap="round">${paths}</g></svg>`;
  return `url("data:image/svg+xml,${encodeURIComponent(tile)}")`;
}

function syncMotion() {
  document.documentElement.dataset.rain = enabled && !document.hidden ? 'on' : 'off';
}

function label() {
  return enabled ? '暂停雨幕' : '播放雨幕';
}
function contents() {
  const shape = enabled ? '<path d="M9.7 8.6v6.8M14.3 8.6v6.8" stroke="currentColor" stroke-width="2" stroke-linecap="round"/>'
    : '<path fill="currentColor" d="M10 7.6v8.8l6.4-4.4z"/>';
  return `<svg width="18" height="18" viewBox="0 0 24 24" fill="none" aria-hidden="true">
    <circle cx="12" cy="12" r="9.25" stroke="currentColor" stroke-width="1.7"/>${shape}</svg><span>${label()}</span>`;
}

export function rainSwitch() {
  return `<button class="cw-rain-switch" type="button" title="${label()}" aria-label="${label()}">${contents()}</button>`;
}

function setMotion(on) {
  enabled = on;
  syncMotion();
  document.querySelectorAll('.cw-rain-switch').forEach(button => {
    button.title = label();
    button.setAttribute('aria-label',label());
    button.innerHTML = contents();
  });
}

export function rainLayers() {
  if (!installed) {
    const style = document.documentElement.style;
    style.setProperty('--cw-fine-rain', rainField(283,181,278,87921,false));
    style.setProperty('--cw-close-rain', rainField(367,237,154,19577,true));
    document.addEventListener('click', event => {
      if (!event.target.closest('.cw-rain-switch')) return;
      overridden = true;
      setMotion(!enabled);
    });
    motion.addEventListener('change', () => { if (!overridden) setMotion(!motion.matches); });
    document.addEventListener('visibilitychange', syncMotion);
    syncMotion();
    installed = true;
  }
  return '<span class="cw-cloud-bank"></span><span class="cw-squall"><i></i></span>';
}
