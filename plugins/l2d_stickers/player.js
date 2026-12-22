(async () => {
  const options = await (await fetch('options')).json();
  const side = Math.min(options.gif ? 1536 : 3072,
    Math.ceil(options.size * (options.framing === '上半身' ? 2.5 : 1.25)));
  const app = new PIXI.Application({
    width: side, height: side, autoStart: false, backgroundAlpha: 0,
    transparent: true, preserveDrawingBuffer: true
  });
  const actor = await PIXI.live2d.Live2DModel.from(options.model, {
    autoInteract: false, autoUpdate: false, motionPreload: 'NONE'
  });
  actor.anchor.set(0.5);
  actor.position.set(side / 2);
  actor.scale.set(side * 0.98 / Math.max(actor.width, actor.height));
  app.stage.addChild(actor);
  if (options.motion && !await actor.motion(...options.motion, 3))
    throw Error('无法播放所选动作');
  if (options.expression !== null && !await actor.expression(options.expression))
    throw Error('无法播放所选表情');
  const frames = [];
  const count = options.gif ? options.frames : 1;
  let elapsed = 0;
  for (let i = 0; i < count; i++) {
    // Sample midpoints without skipping a fixed warmup at the start of short motions.
    const target = options.gif ? (i + 0.5) * options.duration_cs * 10 / count : 800;
    const steps = Math.ceil((target - elapsed) * 30 / 1000 - 1e-8);
    for (let step = 0; step < steps; step++) {
      actor.update((target - elapsed) / steps);
      app.render();
    }
    elapsed = target;
    frames.push(app.view.toDataURL().split(',')[1]);
  }
  window.stickerResult = {frames};
})().catch(error => { window.stickerResult = {error: String(error)}; });
