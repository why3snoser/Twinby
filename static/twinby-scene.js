/* Night valley from /valley.js in the supplied elesh-portfolio.netlify.app capture.
   Original Three.js r128 terrain, flowers, and camera choreography. */
(() => {
  const host = document.getElementById('valley');
  if (!host) return;

  const video = host.querySelector('.valley-video');
  const vignette = document.getElementById('vignette');
  const reducedMotion = matchMedia('(prefers-reduced-motion: reduce)');
  const root = document.documentElement;
  let lastScroll = scrollY;
  let boost = 0;

  function onScroll() {
    const scroll = Math.max(0, scrollY);
    boost = Math.min(boost + Math.abs(scroll - lastScroll) * .05, 32);
    lastScroll = scroll;
    host.style.opacity = (1 - Math.min(scroll / innerHeight, 1) * .7).toFixed(3);
    root.toggleAttribute('data-toolbar-solid', scroll > 32);
  }

  function syncVideo() {
    if (!video) return;
    if (document.hidden || reducedMotion.matches || host.hasAttribute('data-valley-ready')) {
      video.autoplay = false;
      video.pause();
    } else if (video.paused) {
      video.play().catch(() => {});
    }
  }

  function showVideo() {
    host.removeAttribute('data-valley-ready');
    vignette?.style.removeProperty('opacity');
    syncVideo();
  }

  addEventListener('scroll', onScroll, { passive: true });
  document.addEventListener('visibilitychange', syncVideo);
  reducedMotion.addEventListener('change', syncVideo);
  onScroll();
  syncVideo();
  if (!window.THREE) return;

  const small = innerWidth < 820 || matchMedia('(pointer: coarse)').matches;
  const canvas = document.createElement('canvas');
  const options = { alpha: true, antialias: false, stencil: true, powerPreference: 'high-performance' };

  let renderer;
  try {
    const context = canvas.getContext('webgl2', options) || canvas.getContext('webgl', options);
    if (!context) return;
    renderer = new THREE.WebGLRenderer({ ...options, canvas, context });
  } catch {
    return;
  }
  renderer.setClearColor(0x000000, 0);
  host.appendChild(renderer.domElement);

  const scene = new THREE.Scene();
  const camera = new THREE.PerspectiveCamera(60, 1, 0.1, 400);

  // ---- terrain: the same height function in JS (camera) and GLSL (points, ground) ----
  const L = 150;                       // depth of the field that loops around the camera
  const EYE = 2.4;                     // camera height above the ground
  const hJS = (x, z) => Math.sin(x * .045) * 2.2 + Math.sin(z * .031 + x * .017) * 2.0 + Math.sin(z * .013) * 3.5 + Math.pow(Math.min(Math.abs(x), 60) / 30, 2) * 5;
  const hGL = `float h(vec2 p){ return sin(p.x*.045)*2.2 + sin(p.y*.031+p.x*.017)*2.0 + sin(p.y*.013)*3.5 + pow(min(abs(p.x),60.)/30.,2.)*5.; }`;
  const pathX = t => Math.sin(t * .007) * 7 + Math.sin(t * .019) * 2;

  // ---- ground: dark hills that fade into the horizon glow ----
  const groundGeo = new THREE.PlaneGeometry(700, L + 40, 160, 110);
  groundGeo.rotateX(-Math.PI / 2);
  groundGeo.translate(0, 0, -(L + 40) / 2 + 12);
  const groundMat = new THREE.ShaderMaterial({
    uniforms: { uTravel: { value: 0 }, uL: { value: L } },
    vertexShader: `${hGL}
      uniform float uTravel; varying float vDist; varying float vY;
      void main(){
        vec3 p = position;
        p.y = h(vec2(p.x, p.z - uTravel)) - .15;
        vY = p.y;
        vec4 mv = modelViewMatrix * vec4(p, 1.);
        vDist = -mv.z;
        gl_Position = projectionMatrix * mv;
      }`,
    fragmentShader: `
      uniform float uL; varying float vDist; varying float vY;
      void main(){
        vec3 near = vec3(.012,.016,.02);
        vec3 far  = vec3(.05,.04,.075);          // horizon haze, close to the CSS sky
        float f = smoothstep(uL*.25, uL*1.05, vDist) * .8;
        vec3 c = mix(near, far, f) + vec3(.01,.012,.01) * clamp(vY*.15, 0., 1.);
        gl_FragColor = vec4(c, 1.);
      }`
  });
  scene.add(new THREE.Mesh(groundGeo, groundMat));

  // ---- points: flowers (0), leaves (1), floating dust (2) ----
  const N_FLOWER = small ? 7000 : 18000;
  const N_LEAF = small ? 9000 : 26000;
  const N_DUST = small ? 160 : 420;
  const N = N_FLOWER + N_LEAF + N_DUST;
  const aPos = new Float32Array(N * 3);   // x, z within the loop, seed
  const aCol = new Float32Array(N * 3);
  const aMisc = new Float32Array(N * 3);  // size, lift above ground, type
  const hex = h => new THREE.Color(h);
  const flowerCols = [
    [hex('#ffffff'), .34], [hex('#f5efe2'), .22], [hex('#ffc2d4'), .16],
    [hex('#c9bcff'), .16], [hex('#a9d4ff'), .12]                          // no orange: white, cream, pink, lilac, blue
  ];
  const leafCols = [hex('#1d5f50'), hex('#2c7d62'), hex('#4b6a36'), hex('#21474f')];
  const pick = () => { let r = Math.random(); for (const [c, w] of flowerCols) { if ((r -= w) <= 0) return c; } return flowerCols[0][0]; };
  const gauss = () => (Math.random() + Math.random() + Math.random() - 1.5) / 1.5;

  for (let i = 0; i < N; i++) {
    const type = i < N_FLOWER ? 0 : i < N_FLOWER + N_LEAF ? 1 : 2;
    const spread = type === 0 ? 46 : type === 1 ? 70 : 30;
    aPos[i * 3] = gauss() * spread;
    aPos[i * 3 + 1] = Math.random() * L;
    aPos[i * 3 + 2] = Math.random();
    let c, size, lift;
    if (type === 0) { c = pick(); size = .16 + Math.random() * .28; lift = .25 + Math.random() * .9; }
    else if (type === 1) { c = leafCols[i % 4]; size = .16 + Math.random() * .26; lift = Math.random() * .35; }
    else { c = hex('#fff6ea'); size = .05 + Math.random() * .07; lift = 1 + Math.random() * 6; }
    aCol.set([c.r, c.g, c.b], i * 3);
    aMisc.set([size, lift, type], i * 3);
  }
  const geo = new THREE.BufferGeometry();
  geo.setAttribute('position', new THREE.BufferAttribute(aPos, 3)); // read as aPos in the shader
  geo.setAttribute('aCol', new THREE.BufferAttribute(aCol, 3));
  geo.setAttribute('aMisc', new THREE.BufferAttribute(aMisc, 3));

  const uniforms = {
    uTravel: { value: 0 }, uTime: { value: 0 }, uL: { value: L },
    uMouse: { value: new THREE.Vector2(9, 9) }, uMouseOn: { value: 0 }, uAspect: { value: 1 },
    uScale: { value: 500 }, uPR: { value: 1 }, uIntro: { value: 0 }, uGather: { value: 0 }
  };
  const mat = new THREE.ShaderMaterial({
    uniforms, transparent: true, depthWrite: false, blending: THREE.AdditiveBlending,
    vertexShader: `${hGL}
      attribute vec3 aCol; attribute vec3 aMisc;
      uniform float uTravel, uTime, uL, uMouseOn, uAspect, uScale, uPR, uIntro, uGather;
      uniform vec2 uMouse;
      varying vec3 vCol; varying float vType, vSeed, vFade, vGlow;
      void main(){
        float seed = position.z, type = aMisc.z;
        float zr = -(uL - mod(position.y + uTravel, uL)) + 8.;     // loops past the camera
        float absZ = zr - uTravel;
        vec3 w = vec3(position.x, 0., zr);
        w.y = h(vec2(w.x, absZ)) + aMisc.y;
        if (type > 1.5) {                                          // dust floats and wanders
          w.y += sin(uTime*.5 + seed*40.)*.6;
          w.x += sin(uTime*.3 + seed*20.)*1.2;
        } else {
          w.x += sin(uTime*1.2 + seed*6.28 + absZ*.2) * .06 * (1. + type);   // wind
        }
        // gather: flowers lift off and drift outward as glowing seeds
        vec3 dir = normalize(vec3(fract(seed*17.3)-.5, .7 + fract(seed*7.1), fract(seed*29.7)-.5));
        float g = uGather * (.6 + fract(seed*91.)*.8);
        w += dir * g * (2.5 + fract(seed*53.)*5.);
        w.y += sin(uTime*.8 + seed*30.) * .4 * uGather;

        vec4 mv = modelViewMatrix * vec4(w, 1.);
        vec4 clip = projectionMatrix * mv;
        float dist = max(-mv.z, .01);

        // flowers bloom as they come closer, leaves grow in further back
        float bloom = type < .5 ? 1. - smoothstep(uL*.22, uL*.8, dist)
                    : type < 1.5 ? 1. - smoothstep(uL*.55, uL*1., dist) : 1.;
        bloom = max(bloom, uGather*.7);
        bloom *= smoothstep(0., 1., uIntro*1.8 - seed*.8);

        // the cursor pushes points away in screen space and lights up the nearest ones
        vec2 ndc = clip.xy / max(abs(clip.w), .001);
        vec2 d = ndc - uMouse; d.x *= uAspect;
        float r = length(d);
        float push = uMouseOn * exp(-r*r / .035) * .11;
        vec2 off = d / max(r, 1e-4) * push; off.x /= uAspect;
        clip.xy += off * clip.w;
        vGlow = uMouseOn * exp(-r*r / .012);

        gl_Position = clip;
        float s = aMisc.x * bloom * uScale / dist;
        gl_PointSize = min(s * (1. + vGlow*.5), 90.*uPR);
        vFade = (1. - smoothstep(uL*.4, uL*.98, dist)) * smoothstep(.6, 2.2, dist);
        vCol = aCol; vType = type; vSeed = seed;
      }`,
    fragmentShader: `
      varying vec3 vCol; varying float vType, vSeed, vFade, vGlow;
      void main(){
        vec2 p = gl_PointCoord*2. - 1.;
        float an = vSeed * 6.2831;
        p = mat2(cos(an), -sin(an), sin(an), cos(an)) * p;
        float r = length(p);
        vec3 col; float a;
        if (vType < .5) {                                  // five-petal flower with a warm core
          float ang = atan(p.y, p.x);
          float R = .42 + .5 * pow(abs(cos(2.5*ang)), 1.4);
          float petal = 1. - smoothstep(R - .18, R, r);
          float core = 1. - smoothstep(.0, .24, r);
          float halo = exp(-r*r*2.6) * .35;
          col = vCol * petal * .95 + vec3(1., .96, .88) * core * .9 + vCol * halo;
          a = max(max(petal, core), halo);
        } else if (vType < 1.5) {                          // leaf: a narrow ellipse
          float leaf = 1. - smoothstep(.6, 1., length(p * vec2(1., 2.8)));
          col = vCol * leaf * .55; a = leaf;
        } else {                                           // dust: soft glowing dot
          float dot = exp(-r*r*5.);
          col = vCol * dot * 1.2; a = dot;
        }
        col += (vCol*.8 + .25) * vGlow * a * 1.4;
        col *= vFade;
        if (a < .01) discard;
        gl_FragColor = vec4(col, a * vFade);
      }`
  });
  const points = new THREE.Points(geo, mat);
  points.frustumCulled = false;
  scene.add(points);

  // ---- stars ride with the camera so they never move ----
  const starGeo = new THREE.BufferGeometry();
  const sp = new Float32Array((small ? 500 : 1200) * 3);
  for (let i = 0; i < sp.length; i += 3) {
    const th = Math.random() * Math.PI * 2, ph = Math.random() * .55 + .05;
    sp[i] = Math.cos(th) * Math.cos(ph) * 300; sp[i + 1] = Math.sin(ph) * 300; sp[i + 2] = Math.sin(th) * Math.cos(ph) * 300;
  }
  starGeo.setAttribute('position', new THREE.BufferAttribute(sp, 3));
  const stars = new THREE.Points(starGeo, new THREE.PointsMaterial({ color: 0xf5efe2, size: 1.2, sizeAttenuation: false, transparent: true, opacity: .55, depthWrite: false }));
  camera.add(stars); scene.add(camera);

  const mouse = new THREE.Vector2(9, 9);
  const look = new THREE.Vector2();
  const ZERO = new THREE.Vector2();
  let mouseTarget = 0;
  let liftOnHover = false;
  let liftOnFocus = false;
  let travel = 40;
  let speed = 0;
  let elapsed = 0;
  let last = null;
  let request = 0;
  let contextLost = false;

  function schedule() {
    if (!request && !document.hidden && !contextLost) request = requestAnimationFrame(frame);
  }

  function stop() {
    cancelAnimationFrame(request);
    request = 0;
    last = null;
  }

  function resize() {
    if (contextLost) return;
    const width = Math.max(1, host.clientWidth);
    const height = Math.max(1, host.clientHeight);
    const pixelRatio = Math.min(devicePixelRatio || 1, small ? 1.5 : 1.75);
    if (renderer.getPixelRatio() !== pixelRatio) renderer.setPixelRatio(pixelRatio);
    renderer.setSize(width, height, false);
    camera.aspect = width / height;
    camera.updateProjectionMatrix();
    uniforms.uAspect.value = camera.aspect;
    uniforms.uPR.value = renderer.getPixelRatio();
    uniforms.uScale.value = height * uniforms.uPR.value / (2 * Math.tan(Math.PI / 6));
    schedule();
  }

  function isLiftControl(target) {
    return target instanceof Element && target.closest('[data-valley-lift]') !== null;
  }

  function frame(now) {
    request = 0;
    const dt = last === null ? 0 : Math.min((now - last) / 1000, .05);
    last = now;
    const reduce = reducedMotion.matches;
    if (!reduce) elapsed += dt;
    const intro = reduce ? 1 : Math.min(elapsed / 3.2, 1);
    const descent = (1 - intro) ** 3;

    boost *= Math.pow(.04, dt);
    if (reduce) {
      speed = 0;
      uniforms.uGather.value = 0;
      uniforms.uMouseOn.value = 0;
      look.set(0, 0);
    } else {
      const gatherTarget = Number(liftOnHover || liftOnFocus);
      uniforms.uGather.value += (gatherTarget - uniforms.uGather.value) * (1 - .15 ** dt);
      const target = (1.6 + Math.min(boost, 14)) * (1 - uniforms.uGather.value);
      speed += (target - speed) * (1 - .2 ** dt);
      travel += speed * dt;
      uniforms.uMouseOn.value += (mouseTarget - uniforms.uMouseOn.value) * (1 - .1 ** dt);
      uniforms.uMouse.value.lerp(mouse, 1 - .002 ** dt);
      look.lerp(mouseTarget ? mouse : ZERO, 1 - .05 ** dt);
    }

    uniforms.uTravel.value = groundMat.uniforms.uTravel.value = travel;
    uniforms.uTime.value = reduce ? 0 : elapsed;
    uniforms.uIntro.value = intro;

    const cx = pathX(travel);
    const ax = pathX(travel + 25);
    const cy = Math.max(hJS(cx, -travel), hJS(cx, -travel - 4)) + EYE + descent * 9;
    camera.position.set(cx, cy, 0);
    camera.lookAt(ax + look.x * 2.2, cy - .9 - descent * 3 + look.y * 1.1, -25);

    try {
      renderer.render(scene, camera);
    } catch {
      showVideo();
      return;
    }

    if (!host.hasAttribute('data-valley-ready')) {
      const gl = renderer.getContext();
      if (gl.isContextLost() || renderer.info.programs.some(program => !gl.getProgramParameter(program.program, gl.LINK_STATUS))) {
        showVideo();
        return;
      }
      host.setAttribute('data-valley-ready', '');
      syncVideo();
    }
    if (vignette) vignette.style.opacity = Math.min(.35 + speed * .05, 1).toFixed(3);
    if (!reduce) schedule();
  }

  addEventListener('resize', resize);
  addEventListener('pointermove', event => {
    if (event.pointerType === 'touch' || reducedMotion.matches) return;
    mouse.set(event.clientX / innerWidth * 2 - 1, 1 - event.clientY / innerHeight * 2);
    mouseTarget = 1;
    liftOnHover = isLiftControl(event.target);
  }, { passive: true });
  document.addEventListener('pointerleave', () => {
    mouseTarget = 0;
    liftOnHover = false;
  });
  document.addEventListener('focusin', event => { liftOnFocus = isLiftControl(event.target); });
  document.addEventListener('focusout', event => { liftOnFocus = isLiftControl(event.relatedTarget); });
  document.addEventListener('visibilitychange', () => {
    if (document.hidden) stop();
    else schedule();
  });
  reducedMotion.addEventListener('change', () => {
    stop();
    schedule();
  });
  renderer.domElement.addEventListener('webglcontextlost', event => {
    event.preventDefault();
    contextLost = true;
    stop();
    showVideo();
  });
  renderer.domElement.addEventListener('webglcontextrestored', () => {
    contextLost = false;
    resize();
  });

  resize();
})();
