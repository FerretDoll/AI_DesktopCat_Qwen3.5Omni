class Pcm16k extends AudioWorkletProcessor {
  constructor(options) {
    super();
    this.step = sampleRate / 16000;
    this.offset = 0;
    this.pending = [];
    this.chunkSamples = options?.processorOptions?.chunkSamples ?? 1600;
  }

  flush() {
    if (!this.pending.length) return;
    const pcm = Int16Array.from(this.pending.splice(0, this.chunkSamples));
    this.port.postMessage(pcm.buffer, [pcm.buffer]);
  }

  process(inputs) {
    const channels = inputs[0];
    const first = channels && channels[0];
    if (!first || !first.length) return true;
    const frames = first.length;
    const width = channels.length;
    while (this.offset < frames) {
      const index = Math.floor(this.offset);
      const next = Math.min(index + 1, frames - 1);
      const frac = this.offset - index;
      let sample = 0;
      for (let channel = 0; channel < width; channel += 1) {
        const data = channels[channel];
        sample += data[index] * (1 - frac) + data[next] * frac;
      }
      sample /= width;
      const clipped = Math.max(-1, Math.min(1, sample));
      this.pending.push(clipped < 0 ? clipped * 0x8000 : clipped * 0x7fff);
      this.offset += this.step;
    }
    this.offset -= frames;
    if (this.pending.length >= this.chunkSamples) this.flush();
    return true;
  }
}

registerProcessor('pcm-16k', Pcm16k);
