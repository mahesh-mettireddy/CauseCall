/**
 * CauseCall AudioWorkletProcessor: downsamples microphone Float32 input
 * from browser AudioContext.sampleRate to 16kHz mono signed 16-bit PCM
 * little-endian frames and computes real RMS energy per emitted chunk.
 */

class CauseCallPcmProcessor extends AudioWorkletProcessor {
  constructor() {
    super();
    this._targetRate = 16000;
    this._chunkSamples = 512; // 32 ms @ 16 kHz (1024 bytes)
    this._outBuffer = new Int16Array(this._chunkSamples);
    this._outIndex = 0;
    this._sumSquares = 0;
    this._resamplePos = 0;
  }

  process(inputs) {
    const input = inputs && inputs[0];
    if (!input || input.length === 0) return true;
    const channel = input[0];
    if (!channel || channel.length === 0) return true;

    const ratio = sampleRate / this._targetRate;

    if (Math.abs(ratio - 1) < 0.001) {
      for (let i = 0; i < channel.length; i++) {
        this._pushSample(channel[i]);
      }
    } else {
      let pos = this._resamplePos;
      while (pos < channel.length) {
        const idx0 = Math.floor(pos);
        const idx1 = Math.min(idx0 + 1, channel.length - 1);
        const frac = pos - idx0;
        const sample = channel[idx0] * (1 - frac) + channel[idx1] * frac;
        this._pushSample(sample);
        pos += ratio;
      }
      this._resamplePos = pos - channel.length;
    }

    return true;
  }

  _pushSample(floatSample) {
    const clamped = Math.max(-1, Math.min(1, floatSample));
    this._sumSquares += clamped * clamped;
    const pcm16 = clamped < 0 ? Math.round(clamped * 32768) : Math.round(clamped * 32767);
    this._outBuffer[this._outIndex++] = pcm16;

    if (this._outIndex >= this._chunkSamples) {
      const rms = Math.sqrt(this._sumSquares / this._chunkSamples);
      const copy = new Int16Array(this._outBuffer);
      this.port.postMessage(
        {
          type: 'pcm',
          buffer: copy.buffer,
          rms,
        },
        [copy.buffer]
      );
      this._outIndex = 0;
      this._sumSquares = 0;
    }
  }
}

registerProcessor('causecall-pcm-processor', CauseCallPcmProcessor);
