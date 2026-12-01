class TeacherPcm16k extends AudioWorkletProcessor {
  constructor() {
    super();
    this.step = sampleRate / 16000;
    this.offset = 0;
    this.pending = [];
    this.port.onmessage = (event) => {
      if (event.data === 'flush') this.flush(true);
    };
  }

  flush(mark) {
    if (this.pending.length) {
      const pcm = Int16Array.from(this.pending.splice(0, this.pending.length));
      this.port.postMessage(pcm.buffer, [pcm.buffer]);
    }
    if (mark) this.port.postMessage({flushed: true});
  }

  process(inputs) {
    const channel = inputs[0] && inputs[0][0];
    if (channel && channel.length) {
      while (this.offset < channel.length) {
        const index = Math.floor(this.offset);
        const next = Math.min(index + 1, channel.length - 1);
        const frac = this.offset - index;
        const sample = channel[index] * (1 - frac) + channel[next] * frac;
        const clipped = Math.max(-1, Math.min(1, sample));
        this.pending.push(clipped < 0 ? clipped * 0x8000 : clipped * 0x7fff);
        this.offset += this.step;
      }
      this.offset -= channel.length;
      if (this.pending.length >= 1600) this.flush(false);
    }
    return true;
  }
}

registerProcessor('teacher-pcm-16k', TeacherPcm16k);
