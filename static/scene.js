/* Live stock as a 3D shelf: one glass bin per product, filled to (stock / full level), coloured by status,
   with a dashed reorder line. Labels, hover card and change badges are HTML overlays (crisp at any zoom).
   - Zoom in/out + horizontal scroll; auto-zoom keeps bins readable when the catalog grows
   - Stock changes animate (boxes drop in on restock, lift out on sale) with a +/- badge
   - A newly added item grows onto the shelf, gets a "New item" badge and is scrolled into view */
(function () {
  const host = document.getElementById("tower");
  const noop = { setStock() {}, setFilter() {}, onPick() {}, setPaused() { return false; }, zoomBy() {}, fit() {},
                 setPan() {}, focus() {}, onView() {}, view() { return { zoom: 1, pan: 0, auto: true, n: 0 }; } };
  if (!window.THREE || !host) { window.Scene3D = noop; return; }

  const reduce = matchMedia("(prefers-reduced-motion: reduce)").matches;
  const STATUS = { ok: 0x1d9e75, low: 0xef9f27, out: 0xe24b4a };
  const UP = 0x1d9e75, DOWN = 0xe24b4a;
  const BIN = { w: 1.3, h: 2.0, d: 1.0, gap: 0.8 };
  const STEP = BIN.w + BIN.gap, MIN_BIN_PX = 100;

  const renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true });
  renderer.setPixelRatio(Math.min(devicePixelRatio, 2));
  renderer.domElement.style.cssText = "position:absolute;inset:0;width:100%;height:100%;display:block";
  host.appendChild(renderer.domElement);
  const overlay = document.createElement("div"); overlay.className = "shelf-labels"; host.appendChild(overlay);
  const tip = document.createElement("div"); tip.className = "shelf-tip"; tip.hidden = true; host.appendChild(tip);
  const empty = document.createElement("div"); empty.className = "shelf-empty"; empty.hidden = true;
  empty.textContent = "No items yet. Add your first item to see it on the shelf."; host.appendChild(empty);

  const scene = new THREE.Scene();
  const cam = new THREE.PerspectiveCamera(30, 2, 0.1, 400);
  scene.add(new THREE.AmbientLight(0xffffff, 0.75));
  const sun = new THREE.DirectionalLight(0xffffff, 0.8); sun.position.set(4, 9, 7); scene.add(sun);
  const root = new THREE.Group(); scene.add(root);

  let bins = {}, order = [], shelf = null, filter = "all", paused = reduce, pickCb = null, viewCb = null;
  let zoom = 1, pan = 0.5, auto = true, sig = "", built = false;
  let dragX = 0, dragging = false, lastX = 0, hover = null, t0 = performance.now();
  const particles = [];

  const G = {
    glass: new THREE.BoxGeometry(BIN.w, BIN.h, BIN.d),
    edges: new THREE.EdgesGeometry(new THREE.BoxGeometry(BIN.w, BIN.h, BIN.d)),
    fill: new THREE.BoxGeometry(BIN.w * 0.9, 1, BIN.d * 0.9),
    cube: new THREE.BoxGeometry(0.2, 0.2, 0.2),
    ring: new THREE.BufferGeometry().setFromPoints([new THREE.Vector3(-BIN.w * 0.62, 0, BIN.d / 2 + 0.02),
                                                    new THREE.Vector3(BIN.w * 0.62, 0, BIN.d / 2 + 0.02)]),
  };
  const cubeMat = { up: new THREE.MeshStandardMaterial({ color: UP, transparent: true }),
                    down: new THREE.MeshStandardMaterial({ color: DOWN, transparent: true }) };

  const visible = () => host.clientWidth > 0 && host.clientHeight > 0 && host.offsetParent !== null;
  const fmt = x => { x = +x; return x === Math.round(x) ? String(x) : (+x.toFixed(2)).toString(); };
  const esc = s => String(s).replace(/[&<>"]/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
  const shortName = n => n.replace(/\s*\(.*?\)\s*/g, " ").trim().split(/\s+/).slice(0, 2).join(" ");
  const totalW = () => Math.max(1, order.length) * STEP;
  const maxZoom = () => Math.max(1, order.length / 1.6);
  const autoZoom = () => {
    const fitN = Math.max(2, Math.floor((host.clientWidth || 800) / MIN_BIN_PX));
    return order.length > fitN ? order.length / fitN : 1;
  };

  function disposeAll() {
    Object.values(bins).forEach(b => {
      [b.glassMat, b.fillMat, b.edgeMat, b.ringMat].forEach(m => m.dispose());
      root.remove(b.group); b.labelTop.remove(); b.labelBottom.remove(); (b.badges || []).forEach(x => x.remove());
    });
    particles.splice(0).forEach(p => { p.mesh.material.dispose(); p.group.remove(p.mesh); });
    if (shelf) { root.remove(shelf); shelf.geometry.dispose(); shelf.material.dispose(); }
    bins = {}; shelf = null;
  }

  function build(products) {
    const keep = {};  // keep fill levels so a rebuild (new item) doesn't re-animate every bin from zero
    Object.entries(bins).forEach(([k, b]) => { keep[k] = { pct: b.pct, p: b.p }; });
    disposeAll();
    order = products.map(p => p.sku);
    const W = totalW();
    shelf = new THREE.Mesh(new THREE.BoxGeometry(W + 0.5, 0.14, BIN.d + 0.7), new THREE.MeshStandardMaterial({ color: 0xb9c0de, roughness: 0.85 }));
    shelf.position.set(0, -0.07, 0); root.add(shelf);
    products.forEach((p, i) => {
      const group = new THREE.Group();
      group.position.set(i * STEP - (order.length - 1) * STEP / 2, 0, 0);
      const glassMat = new THREE.MeshStandardMaterial({ color: 0xffffff, transparent: true, opacity: 0.08, depthWrite: false, emissive: 0x000000 });
      const glass = new THREE.Mesh(G.glass, glassMat); glass.position.y = BIN.h / 2; glass.userData.sku = p.sku;
      const edgeMat = new THREE.LineDashedMaterial({ color: 0x888780, dashSize: 1000, gapSize: 0 });
      const edges = new THREE.LineSegments(G.edges, edgeMat); edges.position.y = BIN.h / 2; edges.computeLineDistances();
      const fillMat = new THREE.MeshStandardMaterial({ color: STATUS.ok, roughness: 0.45, transparent: true, opacity: 0.92, emissive: 0x000000 });
      const fill = new THREE.Mesh(G.fill, fillMat); fill.scale.y = 0.001;
      const ringMat = new THREE.LineDashedMaterial({ color: 0x444441, dashSize: 0.1, gapSize: 0.06 });
      const ring = new THREE.LineSegments(G.ring, ringMat); ring.computeLineDistances();
      group.add(glass, edges, fill, ring); root.add(group);
      const labelTop = document.createElement("div"); labelTop.className = "shelf-pct";
      const labelBottom = document.createElement("div"); labelBottom.className = "shelf-name";
      overlay.append(labelTop, labelBottom);
      const k = keep[p.sku];
      bins[p.sku] = { group, glass, edges, fill, ring, glassMat, fillMat, edgeMat, ringMat, labelTop, labelBottom,
                      pct: k ? k.pct : 0, target: 0, p: k ? k.p : null, flash: 0, flashCol: UP, lift: 0, grow: 1 };
    });
    empty.hidden = products.length > 0;
    if (auto) zoom = autoZoom();
    zoom = Math.min(Math.max(1, zoom), maxZoom());
    fitCamera(); emitView();
  }

  // Fit the visible window of bins (zoom) with room for badges above and labels below, then centre vertically.
  function fitCamera() {
    const w = host.clientWidth || 600, h = host.clientHeight || 300;
    cam.aspect = w / h; renderer.setSize(w, h, false); cam.clearViewOffset();
    if (!order.length) { cam.position.set(0, 3, 10); cam.lookAt(0, 1, 0); cam.updateProjectionMatrix(); renderer.clear(); return; }
    const W = totalW(), visW = Math.min(W, W / zoom);
    const cx = (-W / 2 + visW / 2) + pan * (W - visW);
    const topPts = [], botPts = [];
    for (const x of [cx - visW / 2 - 0.25, cx + visW / 2 + 0.25]) {
      topPts.push(new THREE.Vector3(x, BIN.h + 0.14, BIN.d / 2), new THREE.Vector3(x, BIN.h + 0.14, -BIN.d / 2));
      botPts.push(new THREE.Vector3(x, -0.14, BIN.d / 2 + 0.35));
    }
    const topPad = 2 * 40 / h, botPad = 2 * 92 / h, sidePad = 2 * 10 / w;
    const target = new THREE.Vector3(cx, BIN.h * 0.5, 0), dir = new THREE.Vector3(0, 0.42, 1).normalize();
    const sway = zoom > 1.01 ? [0] : [-0.1, 0, 0.1];
    const proj = (p, a) => p.clone().applyAxisAngle(new THREE.Vector3(0, 1, 0), a).project(cam);
    let dist = 3;
    for (let k = 0; k < 80; k++) {
      cam.position.copy(target).addScaledVector(dir, dist); cam.lookAt(target); cam.updateMatrixWorld(); cam.updateProjectionMatrix();
      const fits = sway.every(a => topPts.every(p => { const q = proj(p, a); return q.y < 1 - topPad && Math.abs(q.x) < 1 - sidePad; }) &&
                                   botPts.every(p => { const q = proj(p, a); return q.y > -1 + botPad && Math.abs(q.x) < 1 - sidePad + 0.08; }));
      if (fits) break;
      dist *= 1.07;
    }
    const top = Math.max(...topPts.map(p => proj(p, 0).y)), bot = Math.min(...botPts.map(p => proj(p, 0).y));
    const shift = ((1 - topPad) + (-1 + botPad) - (top + bot)) / 2;
    if (Math.abs(shift) > 0.01) { cam.setViewOffset(w, h, 0, shift * h / 2, w, h); cam.updateProjectionMatrix(); }
  }

  function emitView() { viewCb && viewCb({ zoom, pan, auto, n: order.length, maxZoom: maxZoom() }); }

  function setStock(products) {
    const s = products.map(p => p.sku).join(",");
    const prevSkus = new Set(order), wasBuilt = built;
    if (s !== sig) { sig = s; build(products); built = true; }
    const added = wasBuilt ? products.filter(p => !prevSkus.has(p.sku)) : [];
    products.forEach(p => {
      const b = bins[p.sku]; if (!b) return;
      const prev = b.p ? +b.p.stock : null, delta = prev === null ? 0 : +p.stock - prev;
      const st = p.alert === "out" ? "out" : p.alert === "low" ? "low" : "ok";
      b.p = p; b.st = st;
      b.target = Math.max(0, Math.min(1, p.stock / (p.full || 1)));
      if (reduce) b.pct = b.target;
      b.fillMat.color.setHex(STATUS[st]);
      b.edgeMat.color.setHex(st === "out" ? STATUS.out : 0x888780);
      b.edgeMat.dashSize = st === "out" ? 0.1 : 1000; b.edgeMat.gapSize = st === "out" ? 0.07 : 0; b.edgeMat.needsUpdate = true;
      b.ring.position.y = BIN.h * Math.min(1, (p.reorder || 0) / (p.full || 1));
      b.labelTop.textContent = st === "out" ? "OUT" : Math.round(b.target * 100) + "%";
      b.labelTop.dataset.st = st;
      const chip = st === "out" ? `<em class="chip out">Out of stock</em>`
        : st === "low" ? `<em class="chip low">Low stock</em>` : `<em class="chip ok">In stock</em>`;
      b.labelBottom.innerHTML = `<strong>${fmt(p.stock)} <i>${esc(p.unit)}</i></strong><b title="${esc(p.name)}">${esc(shortName(p.name))}</b>${chip}<small>${esc(p.sku)}</small>`;
      b.labelBottom.dataset.st = st;
      if (Math.abs(delta) > 1e-6 && visible()) animateChange(b, delta, p);
    });
    added.forEach(p => { const b = bins[p.sku]; if (b) introduce(b, p); });
    applyFilter();
  }

  function badge(b, text, cls) {
    const el = document.createElement("div");
    el.className = "shelf-delta " + cls; el.textContent = text;
    overlay.appendChild(el); b.badges = (b.badges || []).concat(el);
    setTimeout(() => { el.remove(); b.badges = (b.badges || []).filter(x => x !== el); }, reduce ? 1800 : 2600);
  }

  function introduce(b, p) {  // new item: grow onto the shelf, boxes drop in, badge, scroll to it
    b.grow = reduce ? 1 : 0; b.pct = reduce ? b.target : 0; b.flash = 1; b.flashCol = 0x6d50df;
    badge(b, "New item added", "new");
    focus(p.sku);
    if (!reduce && p.stock > 0) setTimeout(() => spawnCubes(b, true, 8), 350);
  }

  function why(m, up) {
    const r = (m && m.reason) || "";
    if (/new item/.test(r)) return "opening stock";
    if (/restock/.test(r)) return "restocked";
    if (/cancel/.test(r)) return `returned (order #${m.order_id} cancelled)`;
    if (/order #\d+ (confirmed|edit)/.test(r)) return up ? `returned (order #${m.order_id} edited)` : `sold · order #${m.order_id}`;
    if (/owner/.test(r)) return "adjusted by owner";
    return up ? "added" : "removed";
  }

  function animateChange(b, delta, p) {
    const up = delta > 0;
    b.flash = 1; b.flashCol = up ? UP : DOWN;
    badge(b, `${up ? "+" : "−"}${fmt(Math.abs(delta))} ${p.unit} ${why(p.last_move, up)}`, up ? "up" : "down");
    if (zoom > 1.01) focus(p.sku, true);
    if (!reduce) spawnCubes(b, up, Math.max(3, Math.min(12, Math.round(Math.abs(delta) / (p.full || 1) * 30))));
  }

  function spawnCubes(b, up, n) {
    for (let i = 0; i < n; i++) {
      const mesh = new THREE.Mesh(G.cube, (up ? cubeMat.up : cubeMat.down).clone());
      const ox = (Math.random() - 0.5) * BIN.w * 0.6, oz = (Math.random() - 0.5) * BIN.d * 0.5;
      const fillTop = BIN.h * Math.max(b.target, 0.02);
      const from = up ? new THREE.Vector3(ox, BIN.h + 1.0 + Math.random() * 0.8, oz) : new THREE.Vector3(ox, fillTop, oz);
      const to = up ? new THREE.Vector3(ox * 0.6, fillTop, oz * 0.6) : new THREE.Vector3(ox * 2.2, BIN.h + 1.4 + Math.random(), oz + 0.6);
      mesh.position.copy(from); mesh.rotation.set(Math.random() * 3, Math.random() * 3, 0); mesh.visible = false;
      b.group.add(mesh);
      particles.push({ mesh, group: b.group, from, to, t: -i * 0.07, dur: 0.9 + Math.random() * 0.3, up });
    }
  }

  function applyFilter() {
    Object.values(bins).forEach(b => {
      const on = filter === "all" || b.st === filter;
      b.fillMat.opacity = on ? 0.92 : 0.15; b.glassMat.opacity = on ? 0.08 : 0.03;
      b.dim = !on;
    });
  }

  // ---- zoom / pan
  function setZoom(z) {
    auto = false;
    const W = totalW(), oldVis = W / zoom, centre = -W / 2 + oldVis / 2 + pan * (W - oldVis);
    zoom = Math.min(Math.max(1, z), maxZoom());
    const vis = W / zoom;
    pan = W - vis > 1e-6 ? Math.min(1, Math.max(0, (centre + W / 2 - vis / 2) / (W - vis))) : 0.5;
    fitCamera(); emitView();
  }
  function setPan(p) { pan = Math.min(1, Math.max(0, p)); fitCamera(); emitView(); }
  function focus(sku, soft) {
    const i = order.indexOf(sku); if (i < 0 || zoom <= 1.01) return;
    const W = totalW(), vis = W / zoom, x = i * STEP - (order.length - 1) * STEP / 2;
    const cur = -W / 2 + vis / 2 + pan * (W - vis);
    if (soft && Math.abs(x - cur) < vis / 2 - STEP / 2) return;  // already in view
    setPan((x + W / 2 - vis / 2) / (W - vis));
  }

  // ---- interaction: drag (pan when zoomed, otherwise tilt), wheel (ctrl = zoom, shift/trackpad = scroll), hover, click
  const ray = new THREE.Raycaster(), mouse = new THREE.Vector2();
  function pick(e) {
    const r = host.getBoundingClientRect();
    mouse.set(((e.clientX - r.left) / r.width) * 2 - 1, -((e.clientY - r.top) / r.height) * 2 + 1);
    ray.setFromCamera(mouse, cam);
    const hit = ray.intersectObjects(Object.values(bins).map(b => b.glass))[0];
    return hit ? bins[hit.object.userData.sku] : null;
  }
  host.addEventListener("pointerdown", e => { dragging = true; lastX = e.clientX; host.dataset.moved = ""; });
  addEventListener("pointerup", () => { dragging = false; });
  host.addEventListener("pointermove", e => {
    if (dragging) {
      const dx = e.clientX - lastX; lastX = e.clientX;
      if (Math.abs(dx) > 1) host.dataset.moved = "1";
      if (zoom > 1.01) setPan(pan - dx / (host.clientWidth * (zoom - 1)));
      else dragX = Math.max(-0.5, Math.min(0.5, dragX + dx * 0.004));
    }
    const b = pick(e); hover = b;
    host.style.cursor = b ? "pointer" : dragging ? "grabbing" : "grab";
    if (!b || !b.p) { tip.hidden = true; return; }
    const p = b.p, hr = host.getBoundingClientRect();
    tip.innerHTML = `<b>${esc(p.name)}</b>
      <span>${fmt(p.stock)} of ${fmt(p.full)} ${esc(p.unit)} left · ${b.st === "out" ? "out of stock" : Math.round(b.target * 100) + "%"}</span>
      <span>Sold today ${fmt(p.sold_today || 0)} ${esc(p.unit)}</span>
      <span>Reorder at ${fmt(p.reorder)} ${esc(p.unit)}${p.days_left != null ? ` · about ${fmt(p.days_left)} day${p.days_left === 1 ? "" : "s"} left` : ""}</span>
      <small>Click for restock and history</small>`;
    tip.hidden = false;
    const x = e.clientX - hr.left, y = e.clientY - hr.top;
    tip.style.left = Math.max(6, Math.min(x + 14, hr.width - 232)) + "px"; tip.style.top = Math.max(6, Math.min(y - 90, hr.height - 120)) + "px";
  });
  host.addEventListener("pointerleave", () => { tip.hidden = true; hover = null; });
  host.addEventListener("click", e => { if (host.dataset.moved) return; const b = pick(e); if (b && pickCb) pickCb(b.p.sku); });
  host.addEventListener("wheel", e => {
    if (e.ctrlKey || e.metaKey) { e.preventDefault(); setZoom(zoom * (e.deltaY < 0 ? 1.15 : 1 / 1.15)); return; }
    const dx = Math.abs(e.deltaX) > Math.abs(e.deltaY) ? e.deltaX : (e.shiftKey ? e.deltaY : 0);
    if (dx && zoom > 1.01) { e.preventDefault(); setPan(pan + dx / (host.clientWidth * (zoom - 1))); }
  }, { passive: false });

  // ---- render loop (does nothing while the dashboard is hidden)
  const v = new THREE.Vector3(), tmp = new THREE.Color();
  function screen(x, y, z, group) {
    v.set(x, y, z); group.localToWorld(v); v.project(cam);
    return [(v.x * 0.5 + 0.5) * host.clientWidth, (-v.y * 0.5 + 0.5) * host.clientHeight];
  }
  let lastW = 0, lastH = 0, lastT = performance.now();
  (function loop(now) {
    requestAnimationFrame(loop);
    const dt = Math.min(0.05, (now - lastT) / 1000); lastT = now;
    if (!visible() || !order.length) return;
    const w = host.clientWidth, h = host.clientHeight;
    if (w !== lastW || h !== lastH) {
      lastW = w; lastH = h;
      if (auto) zoom = Math.min(autoZoom(), maxZoom());
      fitCamera(); emitView();
    }
    const t = (now - t0) / 1000;
    if (!dragging) dragX *= 0.985;
    root.rotation.y = zoom > 1.01 ? 0 : (paused || hover ? 0 : Math.sin(t * 0.35) * 0.08) + dragX;
    // label density follows the on-screen space per bin, so zooming out never piles labels on top of each other
    if (order.length > 1) {
      const a = screen(0, 0, BIN.d / 2, bins[order[0]].group)[0], c = screen(0, 0, BIN.d / 2, bins[order[1]].group)[0];
      const gap = Math.abs(c - a);
      overlay.dataset.density = gap >= 88 ? "full" : gap >= 64 ? "compact" : gap >= 42 ? "min" : "tiny";
    } else overlay.dataset.density = "full";
    Object.values(bins).forEach(b => {
      b.pct += (b.target - b.pct) * (reduce ? 1 : 0.06);
      if (b.grow < 1) b.grow = Math.min(1, b.grow + dt * 1.6);
      const g = b.grow < 1 ? 1 - Math.pow(1 - b.grow, 3) * Math.cos(b.grow * 9) : 1;   // springy grow-in
      b.group.scale.setScalar(Math.max(0.01, g));
      const fh = Math.max(0.001, BIN.h * b.pct);
      b.fill.visible = b.pct > 0.004;
      b.fill.scale.y = fh; b.fill.position.y = fh / 2;
      b.lift += ((hover === b ? 0.12 : 0) - b.lift) * 0.2;
      b.group.position.y = b.lift;
      b.flash = Math.max(0, b.flash - dt * 0.7);
      b.glassMat.emissive.setHex(b.flash > 0 ? b.flashCol : hover === b ? 0x334477 : 0x000000);
      b.glassMat.emissiveIntensity = b.flash > 0 ? b.flash * 0.8 : 1;
      b.fillMat.emissive.copy(tmp.setHex(b.flashCol)).multiplyScalar(b.flash * 0.35);
      let [x, y] = screen(0, b.st === "out" ? BIN.h * 0.55 : Math.max(fh, BIN.h * 0.18) + 0.14, BIN.d / 2, b.group);
      const off = x < 30 || x > w - 30;  // bins scrolled (partly) out of view: hide their labels
      b.labelTop.style.display = b.labelBottom.style.display = off || b.grow < 0.6 ? "none" : "";
      b.labelTop.style.transform = `translate(${x}px, ${y}px) translate(-50%, -100%)`;
      b.labelTop.style.opacity = b.labelBottom.style.opacity = b.dim ? 0.3 : 1;
      (b.badges || []).forEach((el, i) => {
        const [bx, by] = screen(0, BIN.h + 0.25, 0, b.group);
        el.style.display = off ? "none" : ""; el.style.left = bx + "px"; el.style.top = (by - 6 - i * 24) + "px";
      });
      [x, y] = screen(0, 0, BIN.d / 2 + 0.3, b.group);
      b.labelBottom.style.transform = `translate(${x}px, ${y + 4}px) translate(-50%, 0)`;
    });
    for (let i = particles.length - 1; i >= 0; i--) {
      const p = particles[i]; p.t += dt;
      const k = Math.max(0, Math.min(1, p.t / p.dur));
      if (p.t < 0) continue;
      p.mesh.visible = true;
      const e = p.up ? k * k : 1 - (1 - k) * (1 - k);
      p.mesh.position.lerpVectors(p.from, p.to, e);
      p.mesh.rotation.x += dt * 4; p.mesh.rotation.y += dt * 3;
      p.mesh.material.opacity = p.up ? (k < 0.85 ? 1 : (1 - k) / 0.15) : 1 - k;
      if (k >= 1) { p.group.remove(p.mesh); p.mesh.material.dispose(); particles.splice(i, 1); }
    }
    renderer.render(scene, cam);
  })(performance.now());

  window.Scene3D = {
    setStock,
    setFilter(f) { filter = f; applyFilter(); },
    setPaused(p) { paused = p || reduce; return paused; },
    onPick(cb) { pickCb = cb; },
    onView(cb) { viewCb = cb; emitView(); },
    zoomBy(f) { setZoom(zoom * f); },
    fit() { auto = true; zoom = Math.min(autoZoom(), maxZoom()); pan = 0.5; fitCamera(); emitView(); },
    setPan, focus,
    view() { return { zoom, pan, auto, n: order.length, maxZoom: maxZoom() }; },
  };
})();
