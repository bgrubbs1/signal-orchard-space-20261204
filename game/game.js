(function () {
  'use strict';

  var TRIP_COST = 15;
  var GOAL = 3;
  var HOME = { id: 'home', name: 'Cartographer Skiff', x: 50, y: 52,
    desc: 'The cartographer ship drifts between silent stations. Click a station to travel, spend fuel, then scan for its signal.' };

  var SITES = [
    { id: 'pollen-relay', name: 'Pollen Relay', x: 16, y: 22, hue: 'teal',
      desc: 'A ring of drifting seed-pods that once carried messages between orchards. Their husks still hum at a low, patient frequency.',
      find: 'Pollen Relay: decoded a lullaby encoded in seed-pod spin rates, a map of routes the orchard keepers sailed.' },
    { id: 'copper-hive', name: 'Copper Hive', x: 80, y: 18, hue: 'copper',
      desc: 'A honeycomb station of oxidised copper cells. Each cell is a tiny archive, warm to the touch of a sensor beam.',
      find: 'Copper Hive: recovered a ledger of seasons, 412 harvest cycles logged in verdigris patterns.' },
    { id: 'lantern-well', name: 'Lantern Well', x: 84, y: 70, hue: 'teal',
      desc: 'A gravity well lit from within by bioluminescent moss. Light falls inward here, pooling at the bottom like water.',
      find: 'Lantern Well: the moss pulses in prime-number intervals. Someone planted it as a beacon for lost ships.' },
    { id: 'graft-spire', name: 'Graft Spire', x: 28, y: 80, hue: 'copper',
      desc: 'Two broken stations fused together by an ancient grafting crew. The seam glows where alloys still knit themselves.',
      find: 'Graft Spire: found the grafters’ signature, a braid of two call-signs that never broadcast alone.' },
    { id: 'quiet-root', name: 'Quiet Root', x: 52, y: 12, hue: 'teal',
      desc: 'A dark asteroid threaded with fibre roots that reach toward every other station, listening.',
      find: 'Quiet Root: the roots carry a faint echo of every signal in the sector, an index of the whole orchard.' }
  ];

  function byId(id) { return document.getElementById(id); }
  var els = {
    map: byId('game-map'), fuel: byId('fuel'), log: byId('log'), scan: byId('scan'),
    restart: byId('restart'), result: byId('result'), count: byId('discovery-count'),
    name: byId('site-name'), desc: byId('site-desc')
  };

  var announcer = document.createElement('div');
  announcer.id = 'announcer';
  announcer.className = 'sr-only';
  announcer.setAttribute('aria-live', 'assertive');
  announcer.setAttribute('role', 'status');
  document.body.appendChild(announcer);

  function freshState() {
    return { fuel: 100, location: 'home', discovered: [], log: [], complete: false };
  }
  window.gameState = freshState();

  function siteById(id) {
    for (var i = 0; i < SITES.length; i++) if (SITES[i].id === id) return SITES[i];
    return null;
  }

  function announce(msg) {
    announcer.textContent = '';
    window.setTimeout(function () { announcer.textContent = msg; }, 20);
  }

  function addLog(msg) {
    window.gameState.log.push(msg);
  }

  // ---- Build map (DOM only, no innerHTML) ----
  var buttons = {};
  var ship;
  var routeLine;

  function buildMap() {
    while (els.map.firstChild) els.map.removeChild(els.map.firstChild);
    var svgNS = 'http://www.w3.org/2000/svg';
    var svg = document.createElementNS(svgNS, 'svg');
    svg.setAttribute('class', 'routes');
    svg.setAttribute('viewBox', '0 0 100 100');
    svg.setAttribute('preserveAspectRatio', 'none');
    svg.setAttribute('aria-hidden', 'true');
    SITES.forEach(function (s) {
      var l = document.createElementNS(svgNS, 'line');
      l.setAttribute('x1', HOME.x); l.setAttribute('y1', HOME.y);
      l.setAttribute('x2', s.x); l.setAttribute('y2', s.y);
      l.setAttribute('class', 'route');
      svg.appendChild(l);
    });
    routeLine = document.createElementNS(svgNS, 'line');
    routeLine.setAttribute('class', 'route-active');
    svg.appendChild(routeLine);
    els.map.appendChild(svg);

    var home = document.createElement('div');
    home.className = 'home-beacon';
    home.style.left = HOME.x + '%';
    home.style.top = HOME.y + '%';
    home.setAttribute('aria-hidden', 'true');
    els.map.appendChild(home);

    SITES.forEach(function (s) {
      var b = document.createElement('button');
      b.type = 'button';
      b.className = 'site site-' + s.hue;
      b.setAttribute('data-site', s.id);
      b.style.left = s.x + '%';
      b.style.top = s.y + '%';
      var orb = document.createElement('span');
      orb.className = 'orb';
      orb.setAttribute('aria-hidden', 'true');
      var label = document.createElement('span');
      label.className = 'site-label';
      label.textContent = s.name;
      b.appendChild(orb);
      b.appendChild(label);
      b.addEventListener('click', function () { travel(s.id); });
      buttons[s.id] = b;
      els.map.appendChild(b);
    });

    ship = document.createElement('div');
    ship.className = 'ship';
    ship.setAttribute('role', 'img');
    ship.setAttribute('aria-label', 'Cartographer skiff');
    var hull = document.createElement('span'); hull.className = 'hull';
    var sail = document.createElement('span'); sail.className = 'sail';
    var trail = document.createElement('span'); trail.className = 'trail';
    ship.appendChild(trail); ship.appendChild(hull); ship.appendChild(sail);
    els.map.appendChild(ship);
  }

  // ---- Actions ----
  function travel(id) {
    var st = window.gameState;
    var s = siteById(id);
    if (!s) return false;
    if (st.complete) { announce('Expedition complete. Restart to fly again.'); return false; }
    if (st.location === id) {
      announce('Already docked at ' + s.name + '.');
      return false;
    }
    if (st.fuel < TRIP_COST) {
      var m = 'Insufficient fuel for ' + s.name + ': need ' + TRIP_COST + ', have ' + st.fuel + '.';
      addLog(m);
      render();
      announce(m);
      return false;
    }
    var from = st.location === 'home' ? HOME : siteById(st.location);
    st.fuel -= TRIP_COST;
    st.location = id;
    addLog('Travelled to ' + s.name + ' (-' + TRIP_COST + ' fuel, ' + st.fuel + ' left).');
    routeLine.setAttribute('x1', from.x); routeLine.setAttribute('y1', from.y);
    routeLine.setAttribute('x2', s.x); routeLine.setAttribute('y2', s.y);
    render();
    announce('Arrived at ' + s.name + '. Fuel ' + st.fuel + '.');
    return true;
  }

  function scan() {
    var st = window.gameState;
    if (st.complete) { announce('Expedition complete. Restart to fly again.'); return false; }
    var s = siteById(st.location);
    if (!s) {
      announce('Nothing to scan at the skiff. Travel to a station first.');
      return false;
    }
    if (st.discovered.indexOf(s.id) !== -1) {
      announce(s.name + ' already scanned.');
      return false;
    }
    st.discovered.push(s.id);
    addLog(s.find);
    if (st.discovered.length >= GOAL) {
      st.complete = true;
      addLog('Expedition complete: three signals woven into the orchard chart.');
    }
    render();
    announce(st.complete ? 'Expedition complete! Three signals recovered.' : 'Signal recovered at ' + s.name + '.');
    return true;
  }

  function restart() {
    window.gameState = freshState();
    routeLine.setAttribute('x1', HOME.x); routeLine.setAttribute('y1', HOME.y);
    routeLine.setAttribute('x2', HOME.x); routeLine.setAttribute('y2', HOME.y);
    render();
    announce('Expedition restarted. Fuel 100.');
  }

  // ---- Render ----
  function render() {
    var st = window.gameState;
    var here = st.location === 'home' ? HOME : siteById(st.location);
    els.fuel.textContent = String(st.fuel);
    els.fuel.parentNode.classList.toggle('low', st.fuel < TRIP_COST);
    els.count.textContent = 'Signals ' + st.discovered.length + '/' + GOAL;
    els.name.textContent = here.name;
    els.desc.textContent = here.desc;

    ship.style.left = here.x + '%';
    ship.style.top = here.y + '%';

    SITES.forEach(function (s) {
      var b = buttons[s.id];
      var found = st.discovered.indexOf(s.id) !== -1;
      b.classList.toggle('current', st.location === s.id);
      b.classList.toggle('found', found);
      b.setAttribute('aria-label', s.name + (found ? ', signal recovered' : '') +
        (st.location === s.id ? ', docked here' : ', travel costs ' + TRIP_COST + ' fuel'));
      if (st.location === s.id) b.setAttribute('aria-current', 'location');
      else b.removeAttribute('aria-current');
    });

    var canScan = st.location !== 'home';
    els.scan.disabled = !canScan;
    els.scan.setAttribute('aria-disabled', String(!canScan));

    while (els.log.firstChild) els.log.removeChild(els.log.firstChild);
    if (st.log.length === 0) {
      var empty = document.createElement('li');
      empty.className = 'empty';
      empty.textContent = 'No entries yet. The orchard is listening.';
      els.log.appendChild(empty);
    }
    for (var i = st.log.length - 1; i >= 0; i--) {
      var li = document.createElement('li');
      li.textContent = st.log[i];
      els.log.appendChild(li);
    }

    if (st.complete) {
      els.result.hidden = false;
      els.result.textContent = 'Expedition complete — ' + st.discovered.length +
        ' signals charted with ' + st.fuel + ' fuel to spare.';
    } else {
      els.result.hidden = true;
      els.result.textContent = '';
    }
  }

  // ---- Wiring ----
  buildMap();
  els.scan.addEventListener('click', scan);
  els.restart.addEventListener('click', restart);
  document.addEventListener('keydown', function (e) {
    if (e.ctrlKey || e.metaKey || e.altKey) return;
    var t = e.target;
    if (t && (t.tagName === 'INPUT' || t.tagName === 'TEXTAREA')) return;
    var k = e.key ? e.key.toLowerCase() : '';
    if (k === 's') { e.preventDefault(); scan(); }
    else if (k === 'r') { e.preventDefault(); restart(); }
    else if (k >= '1' && k <= '5') {
      var s = SITES[Number(k) - 1];
      if (s) { e.preventDefault(); buttons[s.id].focus(); travel(s.id); }
    }
  });
  restart();
  window.gameState.log.length = 0;
  render();
  announcer.textContent = '';
})();
