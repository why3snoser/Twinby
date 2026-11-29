(() => {
  const canvas = document.querySelector('.hero-landscape');
  const context = canvas?.getContext('2d');
  if (!context) return;

  const hero = canvas.closest('.page-heading');
  const reducedMotion = matchMedia('(prefers-reduced-motion: reduce)');
  const colors = ['#584173', '#7762ac', '#9577cf', '#c29cf1', '#f0d6ff', '#cadfff', '#ffdbe9'];
  const depths = 118;
  let seed = 81273;
  function random() {
    seed = (Math.imul(seed, 1664525) + 1013904223) >>> 0;
    return seed / 4294967296;
  }

  const terrain = Array.from({length: 106 * 105}, (_, index) => {
    const x = (index % 106 - 52.5 + random()) * 1.67;
    const z = (Math.floor(index / 106) + random()) * depths / 105;
    const light = random();
    const color = light < .36 ? 0 : light < .63 ? 1 : light < .81 ? 2 :
      light < .90 ? 3 : light < .95 ? 4 : light < .98 ? 5 : 6;
    return {x, z, color, size: .53 + random() ** 2 * 1.32, phase: random() * 6.28};
  });
  const stars = Array.from({length: 210}, () => ({
    x: random(), y: random(), size: .25 + random() ** 3 * 1.09, phase: random() * 6.28
  }));

  let width = 0;
  let height = 0;
  let pixelRatio = 0;
  let time = 0;
  let lastFrame = null;
  let frame = 0;
  let visible = false;
  let targetX = 0;
  let targetY = 0;
  let cameraX = 0;
  let cameraY = 0;

  function draw() {
    if (!width || !height) return;
    const center = width * (width < 580 ? .58 : .61) + cameraX * 17;
    const horizon = height * .43 + cameraY * 10;
    const focal = height * .82;
    context.clearRect(0, 0, width, height);
    context.fillStyle = '#e6d9ff';
    for (const star of stars) {
      context.globalAlpha = .13 + .23 * (1 + Math.sin(time * .38 + star.phase)) / 2;
      const x = (star.x + cameraX * .008 + 1) % 1 * width;
      context.fillRect(x, star.y * horizon * 1.12, star.size, star.size);
    }

    const paths = colors.map(() => new Path2D());
    const glows = new Path2D();
    const travel = time * 4.9;
    const travelOffset = travel % depths;
    const stride = width < 560 ? 2 : 1;
    for (let index = 0; index < terrain.length; index += stride) {
      const particle = terrain[index];
      const z = (particle.z - travelOffset + depths) % depths + 3;
      const scale = focal / z;
      const x = particle.x;
      const screenX = center + (x - cameraX * .85) * scale;
      if (screenX < -4 || screenX > width + 4) continue;

      const distance = z + travel;
      const valley = Math.sin(distance * .047) * 6.5 + Math.cos(distance * .112) * 2.5;
      const side = (x - valley) / 18;
      const ridge = (1 - Math.exp(-side * side)) * (7.4 + Math.sin(distance * .063 + x * .13) * 3.9);
      const elevation = ridge + Math.sin(distance * .093 - x * .16) * 1.7 +
        Math.cos(x * .27 + distance * .148) * 1.12;
      const drift = Math.sin(time * 1.1 + particle.phase) * .12;
      const screenY = horizon + (7.3 - elevation + drift) * scale;
      if (screenY < -4 || screenY > height + 4) continue;

      const radius = Math.min(2.5, particle.size * (.28 + 22 / z));
      const color = z > 81 ? Math.min(1, particle.color) : z > 56 ? Math.min(3, particle.color) : particle.color;
      const path = paths[color];
      if (radius < .7) {
        path.rect(screenX, screenY, radius * 1.5, radius * 1.5);
      } else {
        path.moveTo(screenX + radius, screenY);
        path.arc(screenX, screenY, radius, 0, Math.PI * 2);
      }
      if (color > 3 && z < 23) {
        glows.moveTo(screenX + radius * 3.5, screenY);
        glows.arc(screenX, screenY, radius * 3.5, 0, Math.PI * 2);
      }
    }

    context.globalAlpha = .135;
    context.fillStyle = '#b385fc';
    context.fill(glows);
    for (const [index, path] of paths.entries()) {
      context.globalAlpha = .5 + index * .064;
      context.fillStyle = colors[index];
      context.fill(path);
    }
    context.globalAlpha = 1;
  }

  function resize() {
    const bounds = canvas.getBoundingClientRect();
    const ratio = Math.min(devicePixelRatio || 1, 1.65);
    if (width === bounds.width && height === bounds.height && pixelRatio === ratio) return;
    width = bounds.width;
    height = bounds.height;
    pixelRatio = ratio;
    canvas.width = Math.round(width * pixelRatio);
    canvas.height = Math.round(height * pixelRatio);
    context.setTransform(pixelRatio, 0, 0, pixelRatio, 0, 0);
    draw();
  }

  function step(now) {
    frame = 0;
    if (lastFrame === null || now - lastFrame >= 1000 / 30 - 1) {
      if (lastFrame !== null) time += Math.min(now - lastFrame, 65) / 1000;
      lastFrame = now;
      cameraX += (targetX - cameraX) * .085;
      cameraY += (targetY - cameraY) * .085;
      draw();
    }
    frame = requestAnimationFrame(step);
  }

  function updateMotion() {
    cancelAnimationFrame(frame);
    frame = 0;
    lastFrame = null;
    if (visible && !document.hidden && !reducedMotion.matches) frame = requestAnimationFrame(step);
  }

  hero.addEventListener('pointermove', event => {
    if (event.pointerType === 'touch') return;
    const bounds = hero.getBoundingClientRect();
    targetX = (event.clientX - bounds.left) / bounds.width * 2 - 1;
    targetY = (event.clientY - bounds.top) / bounds.height * 2 - 1;
  }, {passive: true});
  hero.addEventListener('pointerleave', () => { targetX = targetY = 0; });
  document.addEventListener('visibilitychange', updateMotion);
  reducedMotion.addEventListener('change', updateMotion);
  new ResizeObserver(resize).observe(hero);

  const surfaces = '.form-panel, .acct-card, .page-inner > fieldset, #presetDetail > fieldset';
  const reveal = new IntersectionObserver(entries => {
    for (const entry of entries) {
      if (!entry.isIntersecting) continue;
      if (entry.target === hero) {
        visible = true;
        updateMotion();
      } else {
        entry.target.classList.add('surface-enter');
        reveal.unobserve(entry.target);
      }
    }
    if (entries.some(entry => entry.target === hero && !entry.isIntersecting)) {
      visible = false;
      updateMotion();
    }
  });
  reveal.observe(hero);
  const main = document.querySelector('.page-inner');
  function visitSurfaces(root, visit) {
    if (root.matches(surfaces)) visit(root);
    root.querySelectorAll(surfaces).forEach(visit);
  }
  visitSurfaces(main, surface => reveal.observe(surface));
  new MutationObserver(changes => {
    for (const change of changes) {
      for (const node of change.removedNodes) {
        if (node.nodeType === Node.ELEMENT_NODE && !node.isConnected) {
          visitSurfaces(node, surface => reveal.unobserve(surface));
        }
      }
      for (const node of change.addedNodes) {
        if (node.nodeType === Node.ELEMENT_NODE && node.isConnected) {
          visitSurfaces(node, surface => reveal.observe(surface));
        }
      }
    }
  }).observe(main, {childList: true, subtree: true});
  resize();
})();
