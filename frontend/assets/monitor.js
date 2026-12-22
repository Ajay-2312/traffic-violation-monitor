const byId = (id) => document.getElementById(id);
const apiBase = window.TRAFFIC_API_BASE || '';
const canvas = byId('calibration');
const ctx = canvas.getContext('2d');
const webcam = byId('webcam');
const capture = document.createElement('canvas');
capture.width = 960;
capture.height = 540;
const captureCtx = capture.getContext('2d', { alpha: false });
let active = null;
let track = null;
let roi = null;
let zone = null;
let gates = { entry: null, exit: null };
let line = { p1: { x: 0.1, y: 0.5 }, p2: { x: 0.9, y: 0.5 } };
let tool = 'line';
let drag = null;
let busy = false;
let modelReady = false;
let shownFrame = null;
let nextBefore = null;
let latestHistoryRequest = 0;
let evidenceUrl = null;
const toolNames = {
  line: 'Drag the two handles to place the stop line.',
  signal: 'Draw a box around the traffic signal for this lane.',
  entry: 'Drag across the lane to mark the first speed line.',
  exit: 'Mark the second speed line at the measured distance downstream.',
  zone: 'Draw the area where vehicles are restricted.',
};
const ruleNames = { red_light: 'Red-light crossing', speeding: 'Speeding', restricted_zone: 'Restricted zone' };

function message(text, error = false) {
  byId('message').textContent = text;
  byId('message').classList.toggle('error', error);
}

async function api(route, options = {}) {
  const headers = new Headers(options.headers);
  const key = sessionStorage.getItem('traffic-access-key');
  if (key) headers.set('Authorization', 'Bearer ' + key);
  const response = await fetch(apiBase + '/api' + route, { ...options, headers, cache: 'no-store' });
  if (!response.ok) {
    if (response.status === 401) byId('access-key').hidden = false;
    const body = await response.json().catch(() => ({}));
    throw new Error(body.error || 'Backend request failed (' + response.status + ').');
  }
  return response;
}

async function json(route, options) {
  return (await api(route, options)).json();
}

function body(method, data) {
  return { method, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(data) };
}

function runRoute(id, suffix = '') {
  return '/runs/' + encodeURIComponent(id) + suffix;
}

function releaseCamera() {
  track?.getTracks().forEach((streamTrack) => streamTrack.stop());
  track = null;
  webcam.srcObject = null;
}

function updateControls() {
  const ready = active?.status === 'ready';
  const editable = ready && shownFrame !== null;
  const running = active?.status === 'running';
  const speed = byId('speed-enabled').checked;
  const restricted = byId('zone-enabled').checked;
  byId('start').disabled = !editable || !roi || !modelReady || busy ||
    (active?.kind === 'webcam' && !track) ||
    (speed && (!gates.entry || !gates.exit || !byId('distance').value || !byId('limit').value)) ||
    (restricted && !zone);
  byId('stop').disabled = !(ready || running) || busy;
  byId('load').disabled = !byId('source').value || running || busy;
  byId('direction').disabled = !editable || busy;
  byId('line-tool').disabled = !editable || busy;
  byId('signal-tool').disabled = !editable || busy;
  byId('entry-tool').disabled = !editable || !speed || busy;
  byId('exit-tool').disabled = !editable || !speed || busy;
  byId('zone-tool').disabled = !editable || !restricted || busy;
  byId('speed-enabled').disabled = !editable || busy;
  byId('zone-enabled').disabled = !editable || busy;
  byId('distance').disabled = !editable || !speed || busy;
  byId('limit').disabled = !editable || !speed || busy;
  canvas.hidden = !editable;
  byId('run-status').textContent = active?.status || 'No source';
  byId('run-status').dataset.status = active?.status || '';
  byId('placeholder').hidden = shownFrame !== null;
}

function updateActive(value, reset = false) {
  active = value;
  if (reset) {
    roi = value.roi;
    zone = value.zone;
    gates = { entry: value.speed?.entry || null, exit: value.speed?.exit || null };
    byId('speed-enabled').checked = Boolean(value.speed);
    byId('zone-enabled').checked = Boolean(value.zone);
    byId('distance').value = value.speed?.distance_m ?? '';
    byId('limit').value = value.speed?.limit_kmh ?? '';
    line = { p1: { ...value.line.p1 }, p2: { ...value.line.p2 } };
    byId('direction').value = value.line.direction;
    setTool('line');
  }
  updateControls();
}

function showFrame(blob) {
  const imageUrl = URL.createObjectURL(blob);
  if (shownFrame) URL.revokeObjectURL(shownFrame);
  shownFrame = imageUrl;
  byId('preview').src = imageUrl;
  byId('preview').hidden = false;
  updateControls();
}

function clearFrame() {
  if (shownFrame) URL.revokeObjectURL(shownFrame);
  shownFrame = null;
  byId('preview').removeAttribute('src');
  byId('preview').hidden = true;
}

async function loadFrame(id) {
  const response = await api(runRoute(id, '/frame'));
  if (response.status === 204) return;
  const blob = await response.blob();
  if (active?.id === id) showFrame(blob);
}

async function cameraFrame(id) {
  captureCtx.drawImage(webcam, 0, 0, capture.width, capture.height);
  const blob = await new Promise((resolve) => capture.toBlob(resolve, 'image/jpeg', 0.75));
  if (!blob) throw new Error('Could not capture a camera frame.');
  const response = await api(runRoute(id, '/camera-frame'),
    { method: 'POST', headers: { 'Content-Type': 'image/jpeg' }, body: blob });
  const image = await response.blob();
  if (active?.id === id) showFrame(image);
}

async function loadSource() {
  const source = byId('source').value;
  const [kind, ...name] = source.split(':');
  const file = byId('file').files[0];
  if (kind === 'upload' && !file) throw new Error('Choose a video file first.');
  releaseCamera();
  if (kind === 'webcam') {
    if (!navigator.mediaDevices?.getUserMedia) throw new Error('Camera access requires HTTPS or localhost.');
    track = await navigator.mediaDevices.getUserMedia({ video: { width: { ideal: 960 }, height: { ideal: 540 } }, audio: false });
    webcam.srcObject = track;
    await webcam.play();
  }
  try {
    let options = body('POST', { kind, name: name.join(':') });
    if (kind === 'upload') {
      const form = new FormData();
      form.append('kind', kind);
      form.append('video', file);
      options = { method: 'POST', body: form };
      message('Uploading video…');
    }
    const chosen = await json('/runs', options);
    clearFrame();
    updateActive(chosen, true);
    if (kind === 'webcam') await cameraFrame(chosen.id);
    else await loadFrame(chosen.id);
    await loadHistory();
    message(modelReady ? 'Preview ready for calibration.' : 'Preview ready. The YOLOX model is missing on the backend.', !modelReady);
  } catch (error) {
    releaseCamera();
    throw error;
  }
}

async function begin() {
  const id = active.id;
  const speed = byId('speed-enabled').checked ? {
    ...gates, distance_m: byId('distance').valueAsNumber, limit_kmh: byId('limit').valueAsNumber,
  } : null;
  await json(runRoute(id, '/settings'), body('PUT', { ...line, roi, speed,
    zone: byId('zone-enabled').checked ? zone : null, direction: byId('direction').value }));
  const running = await json(runRoute(id, '/start'), { method: 'POST' });
  updateActive(running);
  message('Detection running.');
}

async function stop() {
  const stopped = await json(runRoute(active.id, '/stop'), { method: 'POST' });
  updateActive(stopped);
  releaseCamera();
  message('Detection stopped.');
  await loadHistory();
}

async function perform(action) {
  if (busy) return;
  busy = true;
  updateControls();
  try {
    await action();
  } catch (error) {
    message(error.message, true);
  } finally {
    busy = false;
    updateControls();
  }
}

function point(event) {
  const rect = canvas.getBoundingClientRect();
  return { x: Math.min(1, Math.max(0, (event.clientX - rect.left) / rect.width)),
           y: Math.min(1, Math.max(0, (event.clientY - rect.top) / rect.height)) };
}

function draw() {
  const { width, height } = canvas;
  ctx.clearRect(0, 0, width, height);
  ctx.strokeStyle = '#66bbff';
  ctx.lineWidth = 3;
  ctx.beginPath();
  ctx.moveTo(line.p1.x * width, line.p1.y * height);
  ctx.lineTo(line.p2.x * width, line.p2.y * height);
  ctx.stroke();
  ctx.fillStyle = '#e9f6ff';
  for (const p of [line.p1, line.p2]) {
    ctx.beginPath();
    ctx.arc(p.x * width, p.y * height, 6, 0, Math.PI * 2);
    ctx.fill();
  }
  if (roi) {
    ctx.strokeStyle = '#ffd171';
    ctx.strokeRect(roi.x1 * width, roi.y1 * height, (roi.x2 - roi.x1) * width, (roi.y2 - roi.y1) * height);
  }
  if (byId('speed-enabled').checked) {
    for (const [name, gate] of Object.entries(gates)) {
      if (!gate) continue;
      ctx.strokeStyle = '#c39aff';
      ctx.beginPath();
      ctx.moveTo(gate.p1.x * width, gate.p1.y * height);
      ctx.lineTo(gate.p2.x * width, gate.p2.y * height);
      ctx.stroke();
      ctx.fillText(name === 'entry' ? 'Speed entry' : 'Speed exit', gate.p1.x * width + 5, gate.p1.y * height - 6);
    }
  }
  if (zone && byId('zone-enabled').checked) {
    ctx.strokeStyle = '#f099db';
    ctx.strokeRect(zone.x1 * width, zone.y1 * height, (zone.x2 - zone.x1) * width, (zone.y2 - zone.y1) * height);
  }
}

function setTool(mode) {
  tool = mode;
  for (const name of Object.keys(toolNames)) byId(name + '-tool').setAttribute('aria-pressed', String(name === mode));
  byId('instruction').textContent = toolNames[mode];
  draw();
}

new ResizeObserver(() => {
  const rect = canvas.parentElement.getBoundingClientRect();
  canvas.width = rect.width;
  canvas.height = rect.height;
  draw();
}).observe(canvas.parentElement);

canvas.addEventListener('pointerdown', (event) => {
  const position = point(event);
  if (tool === 'line') {
    const distance = (p) => Math.hypot((p.x - position.x) * canvas.width, (p.y - position.y) * canvas.height);
    const handle = distance(line.p1) < distance(line.p2) ? 'p1' : 'p2';
    if (distance(line[handle]) > 24) return;
    drag = { handle };
  } else {
    const previous = tool === 'signal' ? roi : tool === 'zone' ? zone : gates[tool];
    drag = { start: position, previous, tool };
  }
  canvas.setPointerCapture(event.pointerId);
});

canvas.addEventListener('pointermove', (event) => {
  if (!drag) return;
  const p = point(event);
  if (drag.handle) line[drag.handle] = p;
  else if (drag.tool === 'entry' || drag.tool === 'exit') gates[drag.tool] = { p1: drag.start, p2: p };
  else {
    const box = { x1: Math.min(p.x, drag.start.x), y1: Math.min(p.y, drag.start.y),
                  x2: Math.max(p.x, drag.start.x), y2: Math.max(p.y, drag.start.y) };
    if (drag.tool === 'signal') roi = box;
    else zone = box;
  }
  draw();
});
function endCalibration(event) {
  if (drag?.tool === 'entry' || drag?.tool === 'exit') {
    const gate = gates[drag.tool];
    if (event.type === 'pointercancel' || !gate ||
        Math.hypot(gate.p1.x - gate.p2.x, gate.p1.y - gate.p2.y) < 0.01) gates[drag.tool] = drag.previous;
  } else if (drag?.start) {
    const box = drag.tool === 'signal' ? roi : zone;
    if (event.type === 'pointercancel' || !box || box.x2 - box.x1 < 0.003 || box.y2 - box.y1 < 0.003) {
      if (drag.tool === 'signal') roi = drag.previous;
      else zone = drag.previous;
    }
  }
  drag = null;
  draw();
  updateControls();
}
canvas.addEventListener('pointerup', endCalibration);
canvas.addEventListener('pointercancel', endCalibration);

async function loadHistory() {
  const data = await json('/runs');
  const select = byId('run-history');
  const picked = select.value;
  select.replaceChildren(new Option('Current run', ''));
  for (const run of data.runs) {
    const date = new Date(run.created_at);
    const label = run.source + ' · ' + date.toLocaleString();
    select.add(new Option(label, run.id));
  }
  select.value = [...select.options].some((option) => option.value === picked) ? picked : '';
  await loadEvents();
  return data.active;
}

async function loadEvents(append = false) {
  const id = byId('run-history').value || active?.id;
  const requestNumber = ++latestHistoryRequest;
  const list = byId('events');
  if (!id) {
    list.replaceChildren();
    byId('empty').hidden = false;
    return;
  }
  const query = append && nextBefore ? '?before=' + nextBefore : '';
  const data = await json(runRoute(id, '/events' + query));
  if (requestNumber !== latestHistoryRequest) return;
  if (!append) list.replaceChildren();
  const items = data.events.map((event) => {
    const li = document.createElement('li');
    const button = document.createElement('button');
    button.className = 'event';
    button.type = 'button';
    const label = document.createElement('strong');
    label.textContent = ruleNames[event.rule] + ' · #' + event.track_id;
    button.title = 'View ' + ruleNames[event.rule].toLowerCase() + ' evidence';
    const timestamp = document.createElement('small');
    timestamp.textContent = event.speed_kmh === null ? event.seconds.toFixed(2) + ' s' : event.speed_kmh + ' km/h';
    button.append(label, timestamp);
    button.addEventListener('click', () => perform(() => showEvidence(event)));
    li.append(button);
    return li;
  });
  list.append(...items);
  nextBefore = data.next_before;
  byId('older').hidden = !nextBefore;
  byId('empty').hidden = list.childElementCount > 0;
}

async function showEvidence(event) {
  const response = await api('/events/' + event.id + '/evidence');
  if (evidenceUrl) URL.revokeObjectURL(evidenceUrl);
  evidenceUrl = URL.createObjectURL(await response.blob());
  byId('evidence').src = evidenceUrl;
  byId('evidence-title').textContent = ruleNames[event.rule] + ' · vehicle #' + event.track_id;
  byId('evidence-dialog').showModal();
}

async function init() {
  const available = await json('/sources');
  modelReady = available.model_ready;
  const source = byId('source');
  source.replaceChildren(new Option('Choose a source', ''), new Option('Upload video', 'upload'),
    new Option('Browser camera', 'webcam'));
  if (available.rtsp) source.add(new Option('Configured IP camera', 'rtsp'));
  for (const name of available.samples) source.add(new Option(name, 'sample:' + name));
  const existing = await loadHistory();
  if (existing) {
    updateActive(existing, true);
    await loadFrame(existing.id);
    await loadEvents();
    if (existing.kind === 'webcam' && ['ready', 'running'].includes(existing.status)) {
      message('Camera access ended when the page closed. Stop the run and reload the browser camera.');
      byId('start').disabled = true;
    }
  }
}

let nextEventRefresh = 0;
async function refresh() {
  const id = active?.id;
  try {
    if (!busy && id && active.status === 'running') {
      if (active.kind === 'webcam' && track) {
        await cameraFrame(id);
      } else if (active.kind !== 'webcam') {
        await loadFrame(id);
      }
      const state = await json(runRoute(id));
      if (active?.id === id) {
        updateActive(state);
        if (state.status !== 'running') {
          releaseCamera();
          message(state.error || 'Detection ' + state.status + '.', Boolean(state.error));
          await loadHistory();
        } else if (!nextBefore && Date.now() > nextEventRefresh && !byId('run-history').value) {
          await loadEvents();
          nextEventRefresh = Date.now() + 2000;
        }
      }
    }
  } catch (error) {
    if (active?.id === id) {
      message(error.message, true);
      if (active.kind === 'webcam') {
        releaseCamera();
        const state = await json(runRoute(id)).catch(() => null);
        if (state) updateActive(state);
      }
    }
  } finally {
    setTimeout(refresh, 250);
  }
}

byId('source').addEventListener('change', () => {
  byId('file-control').hidden = byId('source').value !== 'upload';
  updateControls();
});
byId('load').addEventListener('click', () => perform(loadSource));
byId('start').addEventListener('click', () => perform(begin));
byId('stop').addEventListener('click', () => perform(stop));
for (const name of Object.keys(toolNames)) {
  byId(name + '-tool').addEventListener('click', () => setTool(name));
}
byId('speed-enabled').addEventListener('change', () => {
  setTool(byId('speed-enabled').checked ? 'entry' : 'line');
  updateControls();
});
byId('zone-enabled').addEventListener('change', () => {
  setTool(byId('zone-enabled').checked ? 'zone' : 'line');
  updateControls();
});
byId('distance').addEventListener('input', updateControls);
byId('limit').addEventListener('input', updateControls);
byId('run-history').addEventListener('change', () => perform(() => loadEvents()));
byId('older').addEventListener('click', () => perform(() => loadEvents(true)));
byId('evidence-dialog').addEventListener('close', () => {
  if (evidenceUrl) URL.revokeObjectURL(evidenceUrl);
  evidenceUrl = null;
  byId('evidence').removeAttribute('src');
});
byId('access-key').addEventListener('click', () => {
  const key = prompt('Enter the monitor access key');
  if (key === null) return;
  sessionStorage.setItem('traffic-access-key', key);
  message('');
  perform(init);
});
window.addEventListener('pagehide', releaseCamera);
byId('access-key').hidden = !apiBase;
perform(init);
setTimeout(refresh, 250);
