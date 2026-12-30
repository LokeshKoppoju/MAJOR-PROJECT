/* Continuous microphone capture and interruptible playback over one authenticated session. */
(() => {
  let live = null;

  function markLatency(name, start) {
    if (start !== undefined) performance.measure(`Lara · ${name}`, {start, end: performance.now()});
  }

  function clearPlayback(session) {
    for (const source of session.playing) {
      try { source.stop(); } catch (_) { /* Already stopped. */ }
    }
    session.playing.clear();
    session.nextTime = 0;
  }

  function stop() {
    const session = live;
    if (!session) return;
    live = null;
    clearPlayback(session);
    session.socket?.close();
    session.stream?.getTracks().forEach(track => track.stop());
    session.capture?.close().catch(() => {});
    session.output?.close().catch(() => {});
  }

  function interrupt() {
    if (!live) return false;
    live.suppressAudio = true;
    if (live.socket?.readyState === WebSocket.OPEN) live.socket.send('interrupt');
    clearPlayback(live);
    voiceState('listening', 'Go ahead. I’m listening.');
    return true;
  }

  function mute() {
    if (!live) return false;
    live.muted = !live.muted;
    live.stream?.getAudioTracks().forEach(track => { track.enabled = !live.muted; });
    document.getElementById('muteVoice').textContent = live.muted ? 'Unmute microphone' : 'Mute microphone';
    voiceState(live.muted ? 'idle' : 'listening', live.muted ? 'Microphone muted.' : 'ElevenLabs live · Listening…');
    return true;
  }

  function play(session, encoded) {
    if (session.suppressAudio) return;
    const output = session.output;
    const bytes = Uint8Array.from(atob(encoded), char => char.charCodeAt(0));
    if (!bytes.length || bytes.length % 2) return;
    const view = new DataView(bytes.buffer);
    const buffer = output.createBuffer(1, bytes.length / 2, session.outputRate);
    const channel = buffer.getChannelData(0);
    for (let i = 0; i < channel.length; i++) channel[i] = view.getInt16(i * 2, true) / 32768;
    const source = output.createBufferSource();
    source.buffer = buffer;
    source.connect(output.destination);
    session.nextTime = Math.max(session.nextTime, output.currentTime + .025);
    source.start(session.nextTime);
    session.nextTime += buffer.duration;
    session.playing.add(source);
    voiceState('speaking', 'ElevenLabs live · Lara is speaking. You can interrupt.');
    source.onended = () => {
      session.playing.delete(source);
      if (live === session && !session.playing.size && !session.muted) {
        voiceState('listening', 'ElevenLabs live · Listening…');
      }
    };
  }

  async function capture(session, rate) {
    const context = new AudioContext({sampleRate: rate});
    session.capture = context;
    await context.resume();
    await context.audioWorklet.addModule('/static/lara-microphone.js');
    if (live !== session) return;
    const microphone = new AudioWorkletNode(context, 'lara-microphone');
    microphone.port.onmessage = ({data}) => {
      if (live === session && !session.muted && session.socket.readyState === WebSocket.OPEN
          && session.socket.bufferedAmount < 65536) session.socket.send(data);
    };
    context.createMediaStreamSource(session.stream).connect(microphone);
    // Keep the worklet active through a silent connection to the output.
    const silent = context.createGain();
    silent.gain.value = 0;
    microphone.connect(silent).connect(context.destination);
  }

  async function start() {
    if (live) return true;
    const session = {playing: new Set(), nextTime: 0, muted: false, suppressAudio: false};
    live = session;
    try {
      // Resume from the button gesture before fetching the short-lived ticket.
      session.output = new AudioContext();
      await session.output.resume();
      const {enabled, ticket} = await api('/api/assistant/live/ticket', 'POST');
      if (live !== session) return true;
      if (!enabled) { stop(); return false; }
      voiceState('processing', 'Connecting to Lara…');
      document.getElementById('muteVoice').textContent = 'Mute microphone';
      const stream = await navigator.mediaDevices.getUserMedia({
        audio: {echoCancellation: true, noiseSuppression: true, autoGainControl: true, channelCount: 1},
      });
      if (live !== session) { stream.getTracks().forEach(track => track.stop()); return true; }
      session.stream = stream;
      const url = new URL('/api/assistant/live/audio', location.href);
      url.protocol = location.protocol === 'https:' ? 'wss:' : 'ws:';
      const socket = new WebSocket(url);
      session.socket = socket;
      socket.onopen = () => socket.send(ticket);
      socket.onclose = () => {
        if (live !== session) return;
        stop();
        voiceState('error', 'ElevenLabs live voice disconnected. Start again or continue by typing.');
        loadConversation().catch(() => {});
      };
      socket.onmessage = async ({data}) => {
        if (live !== session) return;
        try {
          const event = JSON.parse(data);
          const received = performance.now();
          switch (event.type) {
            case 'voice_error':
              stop();
              voiceState('error', 'ElevenLabs rejected the connection (HTTP '+event.status+'). Check the API key and Speech Engine ID.');
              break;
            case 'ready':
              session.outputRate = event.output_rate;
              await capture(session, event.input_rate);
              if (live === session) voiceState('listening', 'ElevenLabs live · Listening…');
              break;
            case 'audio':
              if (!session.suppressAudio && session.firstAudioPending) {
                session.firstAudioPending = false;
                markLatency('transcript to first audio', session.turnStart);
              }
              play(session, event.audio_event.audio_base_64);
              break;
            case 'interruption':
              session.suppressAudio = true;
              clearPlayback(session);
              markLatency('interruption event to playback stop', received);
              voiceState('listening', 'Go ahead. I’m listening.');
              break;
            case 'user_transcript':
              session.suppressAudio = false;
              session.turnStart = received;
              session.firstAudioPending = true;
              document.getElementById('voiceTranscript').textContent = event.user_transcription_event.user_transcript;
              voiceState('processing', 'Lara is working on it…');
              break;
            case 'parkflow_turn':
              markLatency('transcript to final response', session.turnStart);
              renderChat(event.state);
              break;
          }
        } catch (_) {
          stop();
          voiceState('error', 'Live audio couldn’t continue. You can still type.');
        }
      };
    } catch (error) {
      if (live === session) {
        stop();
        voiceState('error', error.message || 'Live voice unavailable.');
      }
    }
    return true;
  }

  window.laraLive = {start, stop, interrupt, mute, active: () => live !== null};
})();
