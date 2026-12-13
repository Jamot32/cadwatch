const fps = 30

// Keep words together. Split long paths and truncate after three subtitle lines.
function wrap(ctx: CanvasRenderingContext2D, text: string, width: number) {
  const fits = (s: string) => ctx.measureText(s).width <= width
  const lines: string[] = []
  let line = ''
  for (const word of text.trim().split(/\s+/)) {
    if (line && !fits(line + ' ' + word)) {
      lines.push(line)
      line = ''
    }
    if (line) line += ' '
    for (const letter of word) {
      if (line && !fits(line + letter)) {
        lines.push(line)
        line = ''
      }
      if (lines.length === 3) {
        const end = [...lines[2]]
        while (end.length && !fits(end.join('') + '…')) end.pop()
        lines[2] = end.join('') + '…'
        return lines
      }
      line += letter
    }
  }
  if (line) lines.push(line)
  return lines
}

function compositor(ctx: CanvasRenderingContext2D, source: HTMLCanvasElement) {
  const { width, height } = ctx.canvas
  const style = getComputedStyle(source)
  const size = Math.max(12, Math.round(Math.min(width / 38, height / 30)))
  const leading = Math.round(size * 1.4)
  ctx.font = '500 ' + size + 'px ' + style.getPropertyValue('--sans')
  ctx.textAlign = 'center'
  ctx.textBaseline = 'middle'
  let previous = '',
    rows: string[] = []
  return (text: string) => {
    if (!source.width || !source.height) return
    // Keep the encoder dimensions constant when the pane is resized.
    const scale = Math.min(width / source.width, height / source.height)
    const w = source.width * scale,
      h = source.height * scale
    ctx.fillStyle = style.getPropertyValue('--scene')
    ctx.fillRect(0, 0, width, height)
    ctx.drawImage(source, (width - w) / 2, (height - h) / 2, w, h)

    if (text !== previous) {
      previous = text
      rows = wrap(ctx, text, width * 0.82)
    }
    if (!rows.length) return
    const boxWidth = Math.max(...rows.map((row) => ctx.measureText(row).width)) + size * 2
    const boxHeight = rows.length * leading + size
    const top = height - boxHeight - size
    ctx.fillStyle = style.getPropertyValue('--bg')
    ctx.globalAlpha = 0.94
    ctx.beginPath()
    ctx.roundRect((width - boxWidth) / 2, top, boxWidth, boxHeight, size / 3)
    ctx.fill()
    ctx.globalAlpha = 1
    ctx.fillStyle = style.getPropertyValue('--text')
    rows.forEach((row, i) => ctx.fillText(row, width / 2, top + size / 2 + leading * (i + 0.5)))
  }
}

function download(video: Blob) {
  const link = document.createElement('a')
  link.href = URL.createObjectURL(video)
  link.download = 'cadwatch-' + new Date().toISOString().replace(/[:.]/g, '-') + '.webm'
  link.click()
  setTimeout(() => URL.revokeObjectURL(link.href), 30_000)
}

export function record(
  canvas: HTMLCanvasElement,
  draw: () => void,
  caption: () => string,
  onEnd: (error?: string) => void,
): () => void {
  const output = document.createElement('canvas')
  let stream: MediaStream | undefined
  function release() {
    stream?.getTracks().forEach((track) => track.stop())
    output.width = 0
  }
  try {
    const mimeType =
      typeof MediaRecorder !== 'undefined' &&
      ['video/webm;codecs=vp9', 'video/webm;codecs=vp8', 'video/webm'].find((type) =>
        MediaRecorder.isTypeSupported(type),
      )
    const ctx = output.getContext('2d', { alpha: false })
    if (!ctx || !mimeType || !output.captureStream) throw new Error('This browser cannot record WebM.')
    if (!canvas.width || !canvas.height) throw new Error('The viewport is empty.')
    const scale = Math.min(
      1,
      1920 / Math.max(canvas.width, canvas.height),
      Math.sqrt((1920 * 1080) / (canvas.width * canvas.height)),
    )
    output.width = Math.max(2, Math.round((canvas.width * scale) / 2) * 2)
    output.height = Math.max(2, Math.round((canvas.height * scale) / 2) * 2)
    const paint = compositor(ctx, canvas)
    stream = output.captureStream(fps)
    const recorder = new MediaRecorder(stream, { mimeType, videoBitsPerSecond: 6_000_000 })
    const chunks: Blob[] = []
    let frame = 0,
      next = 0,
      failure: string | undefined
    function stop() {
      cancelAnimationFrame(frame)
      if (recorder.state !== 'inactive') recorder.stop()
    }
    recorder.ondataavailable = (e) => {
      if (e.data.size) chunks.push(e.data)
    }
    recorder.onerror = () => {
      failure = 'The video encoder failed.'
      stop()
    }
    recorder.onstop = () => {
      cancelAnimationFrame(frame)
      release()
      if (!failure && !chunks.length) failure = 'No frames were recorded.'
      if (!failure) download(new Blob(chunks, { type: 'video/webm' }))
      onEnd(failure)
    }
    function tick(now: number) {
      if (now >= next - 1) {
        // Read the WebGL drawing buffer before the browser clears it.
        try {
          draw()
          paint(caption())
        } catch {
          failure = 'Couldn’t capture the viewport.'
          stop()
          return
        }
        next = Math.max(now, next) + 1000 / fps
      }
      frame = requestAnimationFrame(tick)
    }
    recorder.start(1000)
    frame = requestAnimationFrame(tick)
    return stop
  } catch (error) {
    release()
    queueMicrotask(() => onEnd(error instanceof Error ? error.message : 'Couldn’t start recording.'))
    return () => {}
  }
}
