const MAX_RECORDING_BYTES = 15 * 1024 * 1024;
const MAX_RECORDING_MS = 60_000;

function chooseMimeType(MediaRecorderImpl) {
  const candidates = ["audio/webm;codecs=opus", "audio/mp4", "audio/webm", "audio/ogg"];
  return candidates.find(type => MediaRecorderImpl.isTypeSupported?.(type)) || "";
}

function formatFromMime(mimeType = "") {
  const type = mimeType.toLowerCase();
  if (type.includes("wav")) return "wav";
  if (type.includes("mpeg") || type.includes("mp3")) return "mp3";
  if (type.includes("flac")) return "flac";
  if (type.includes("ogg")) return "ogg";
  if (type.includes("mp4") || type.includes("m4a")) return "m4a";
  if (type.includes("webm")) return "webm";
  throw new Error("This browser did not produce a supported audio format.");
}

async function blobToBase64(blob) {
  const bytes = new Uint8Array(await blob.arrayBuffer());
  let binary = "";
  const chunkSize = 0x8000;
  for (let offset = 0; offset < bytes.length; offset += chunkSize) {
    binary += String.fromCharCode(...bytes.subarray(offset, offset + chunkSize));
  }
  return btoa(binary);
}

export class VoiceController {
  constructor({ api, onStatus = () => {}, onTranscript = () => {}, onError = () => {},
    mediaDevices = globalThis.navigator?.mediaDevices, MediaRecorderImpl = globalThis.MediaRecorder,
    AudioImpl = globalThis.Audio, urlApi = globalThis.URL }) {
    this.api = api;
    this.onStatus = onStatus;
    this.onTranscript = onTranscript;
    this.onError = onError;
    this.mediaDevices = mediaDevices;
    this.MediaRecorderImpl = MediaRecorderImpl;
    this.AudioImpl = AudioImpl;
    this.urlApi = urlApi;
    this.state = "idle";
    this.recorder = null;
    this.stream = null;
    this.chunks = [];
    this.cancelled = false;
    this.generation = 0;
    this.abortController = null;
    this.audio = null;
    this.objectUrl = null;
    this.recordingTimer = null;
  }

  #setState(state, message = "") {
    this.state = state;
    this.onStatus(state, message);
  }

  async startRecording() {
    if (this.state !== "idle") return false;
    if (!this.mediaDevices?.getUserMedia || !this.MediaRecorderImpl) {
      this.onError("Voice recording is unavailable in this browser. You can still type to Michael.");
      return false;
    }
    const generation = ++this.generation;
    this.cancelled = false;
    this.chunks = [];
    this.#setState("recording", "Requesting microphone access…");
    try {
      this.stream = await this.mediaDevices.getUserMedia({ audio: true });
      if (generation !== this.generation) {
        this.#stopTracks();
        return false;
      }
      const mimeType = chooseMimeType(this.MediaRecorderImpl);
      this.recorder = new this.MediaRecorderImpl(
        this.stream, mimeType ? { mimeType } : undefined,
      );
      this.recorder.addEventListener("dataavailable", event => {
        if (event.data?.size) this.chunks.push(event.data);
      });
      this.recorder.addEventListener("error", () => {
        this.#stopTracks();
        this.#setState("idle");
        this.onError("The microphone recording failed. You can still type to Michael.");
      }, { once: true });
      this.recorder.addEventListener("stop", () => { void this.#transcribe(generation); }, { once: true });
      this.recorder.start(250);
      this.#setState("recording", "Listening… tap Finish when you’re done.");
      this.recordingTimer = setTimeout(() => this.finishRecording(), MAX_RECORDING_MS);
      return true;
    } catch (error) {
      this.#stopTracks();
      this.#setState("idle");
      const denied = error?.name === "NotAllowedError" || error?.name === "PermissionDeniedError";
      this.onError(denied
        ? "Microphone access was denied. Check browser permissions or type to Michael."
        : "Could not start the microphone. You can still type to Michael.");
      return false;
    }
  }

  finishRecording() {
    clearTimeout(this.recordingTimer);
    this.recordingTimer = null;
    if (this.recorder?.state === "recording") this.recorder.stop();
  }

  async #transcribe(generation) {
    this.#stopTracks();
    if (this.cancelled || generation !== this.generation) return;
    const blob = new Blob(this.chunks, { type: this.chunks[0]?.type || this.recorder?.mimeType || "" });
    this.chunks = [];
    if (!blob.size || blob.size > MAX_RECORDING_BYTES) {
      this.#setState("idle");
      this.onError("Recording must be non-empty and no larger than 15 MB. You can still type to Michael.");
      return;
    }
    let format;
    try { format = formatFromMime(blob.type); }
    catch (error) { this.#setState("idle"); this.onError(error.message); return; }
    this.#setState("transcribing", "Transcribing your message…");
    this.abortController = new AbortController();
    try {
      const transcript = await this.api.transcribe(
        await blobToBase64(blob), format, this.abortController.signal,
      );
      if (this.cancelled || generation !== this.generation) return;
      if (!transcript?.text?.trim()) throw new Error("No speech was detected in the recording.");
      this.#setState("sending", "Sending your message to Michael…");
      await this.onTranscript(transcript.text.trim());
      if (this.state === "sending") this.#setState("idle");
    } catch (error) {
      if (!this.cancelled && generation === this.generation) {
        this.#setState("idle");
        this.onError(`${error.message || "Voice transcription failed."} Typed chat is still available.`);
      }
    } finally {
      this.abortController = null;
    }
  }

  async speak(text) {
    if (!this.AudioImpl || !this.urlApi?.createObjectURL) return false;
    if (this.state === "speaking") {
      this.generation += 1;
      this.abortController?.abort();
      this.#finishSpeaking();
    }
    const generation = ++this.generation;
    this.#setState("speaking", "Michael is speaking…");
    this.abortController = new AbortController();
    try {
      const blob = await this.api.speech(text.slice(0, 4000), this.abortController.signal);
      if (generation !== this.generation) return false;
      this.objectUrl = this.urlApi.createObjectURL(blob);
      this.audio = new this.AudioImpl(this.objectUrl);
      this.audio.addEventListener("ended", () => this.#finishSpeaking(), { once: true });
      this.audio.addEventListener("error", () => {
        this.#finishSpeaking();
        this.onError("Could not play the spoken response. The written result is available in chat.");
      }, { once: true });
      await this.audio.play();
      return true;
    } catch (error) {
      if (generation === this.generation) {
        this.#finishSpeaking();
        this.onError(`${error.message || "Voice output failed."} The written result is available in chat.`);
      }
      return false;
    }
  }

  stop() {
    if (this.state === "recording") {
      this.cancelled = true;
      this.generation += 1;
      clearTimeout(this.recordingTimer);
      this.recordingTimer = null;
      if (this.recorder?.state === "recording") this.recorder.stop();
      this.chunks = [];
      this.#stopTracks();
      this.#setState("idle");
    } else if (this.state === "transcribing") {
      this.cancelled = true;
      this.generation += 1;
      this.abortController?.abort();
      this.#setState("idle");
    } else if (this.state === "speaking") {
      this.generation += 1;
      this.abortController?.abort();
      this.#finishSpeaking();
    }
  }

  #stopTracks() {
    for (const track of this.stream?.getTracks?.() || []) track.stop();
    this.stream = null;
  }

  #finishSpeaking() {
    this.audio?.pause?.();
    this.audio = null;
    if (this.objectUrl) this.urlApi.revokeObjectURL(this.objectUrl);
    this.objectUrl = null;
    this.abortController = null;
    this.#setState("idle");
  }

  stopSpeaking() {
    if (this.audio || this.objectUrl) this.#finishSpeaking();
  }
}

export { formatFromMime };
