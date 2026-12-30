/* Capture mono PCM in 40 ms packets. The AudioContext negotiates the provider rate. */
class LaraMicrophone extends AudioWorkletProcessor {
  constructor() {
    super();
    this.packet = new ArrayBuffer(Math.round(sampleRate * .04) * 2);
    this.offset = 0;
  }

  process(inputs) {
    const samples = inputs[0]?.[0];
    if (!samples) return true;
    for (const sample of samples) {
      const view = new DataView(this.packet);
      view.setInt16(this.offset, Math.round(Math.max(-1, Math.min(1, sample)) * 32767), true);
      this.offset += 2;
      if (this.offset === this.packet.byteLength) {
        const packet = this.packet;
        this.port.postMessage(packet, [packet]);
        this.packet = new ArrayBuffer(Math.round(sampleRate * .04) * 2);
        this.offset = 0;
      }
    }
    return true;
  }
}
registerProcessor('lara-microphone', LaraMicrophone);
