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
  for (let i = 1; i <= (options.gif ? 66 : 24); i++) {
    actor.update(1000 / 30);
    app.render();
    if (i % 3 === 0 && (options.gif ? i > 6 : i === 24))
      frames.push(app.view.toDataURL().split(',')[1]);
  }
  window.stickerResult = {frames};
})().catch(error => { window.stickerResult = {error: String(error)}; });
