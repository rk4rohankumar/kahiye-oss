// The only module that imports @pipecat-ai/*; TestCallButton loads it with import() on click so no page ships it up front.

export type TestCallSession = { end(): Promise<void> };

type Opts = {
  offerUrl: string;
  onConnected(): void;
  onBotTrack(track: MediaStreamTrack): void;
  onEnded(): void;
  onFailed(err: unknown): void;
  onMicReady(): void;
  /** Aborted when the author ends the call or leaves the page while the session is still opening. */
  signal?: AbortSignal;
};

export async function openTestCall(opts: Opts): Promise<TestCallSession> {
  const [{ LogLevel, PipecatClient }, { SmallWebRTCTransport }] = await Promise.all([import("@pipecat-ai/client-js"), import("@pipecat-ai/small-webrtc-transport")]);
  if (opts.signal?.aborted) return { end: async () => {} };

  // Before the transport connects, every failure also rejects connect() with the offer's HTTP status;
  // that rejection is the one reported. After it connects, transport state and disconnects are reported.
  let connected = false;
  let errored = false;
  let done = false;
  const settle = (report: () => void) => {
    if (done) return;
    done = true;
    report();
  };

  const client = new PipecatClient({
    transport: new SmallWebRTCTransport({ iceServers: [] }),
    enableMic: true,
    enableCam: false,
    callbacks: {
      onTransportStateChanged(state) {
        if (state === "connected" && !connected && !done) {
          connected = true;
          opts.onConnected();
        } else if (state === "error" && connected) {
          errored = true;
          settle(() => opts.onFailed(new Error("transport error")));
        }
      },
      onTrackStarted(track, participant) {
        // The transport reports remote tracks without a participant; only the local mic carries {local: true}.
        if (track.kind === "audio" && !participant?.local && !done) opts.onBotTrack(track);
      },
      onBotDisconnected() {
        // The engine ended the call (peerLeft); without this the transport renegotiates a dead pc_id.
        if (connected) settle(opts.onEnded);
      },
      onDisconnected() {
        if (connected && !errored) settle(opts.onEnded);
      },
      onError(message) {
        if (connected) settle(() => opts.onFailed(message));
      },
    },
  });
  client.setLogLevel(LogLevel.WARN);

  const release = async () => {
    for (const track of Object.values(client.tracks().local)) track?.stop();
    await client.disconnect();
  };

  try {
    // Daily's device layer reports a denied microphone as an event, not an error; ask once here so a denial throws NotAllowedError.
    const probe = await navigator.mediaDevices.getUserMedia({ audio: true });
    for (const track of probe.getTracks()) track.stop();
    if (!opts.signal?.aborted) await client.initDevices();
  } catch (err) {
    done = true;
    await release().catch(() => {});
    throw err;
  }
  if (opts.signal?.aborted) {
    done = true;
    await release().catch(() => {});
    return { end: async () => {} };
  }
  opts.onMicReady();

  // RTVI is off in the pipeline, so connect() never resolves (Ruling 18); it rejects on a refused offer or a failed start.
  client.connect({ webrtcRequestParams: { endpoint: opts.offerUrl } }).catch((err: unknown) => settle(() => opts.onFailed(err)));

  return {
    async end() {
      done = true;
      await release();
    },
  };
}
