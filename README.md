# 🎙️ Audio

**Voice AI on Azure: realtime voice agents, speech recognition and meeting intelligence.**
语音 AI 实践：实时语音 Agent、语音识别、会议智能。

[← Back to profile](https://github.com/henrynn) · Topics: [Agent](https://github.com/henrynn/agent) · [Audio](https://github.com/henrynn/audio) · [Video](https://github.com/henrynn/video) · [LLM](https://github.com/henrynn/llm)

## Projects

| Project | What it is | Stack | Status |
|---|---|---|---|
| [voice-agent-realtime](./voice-agent-realtime) | Browser voice assistant on the Azure OpenAI / AI Foundry Realtime API: WebRTC realtime voice, tool calling, Chinese UI | Node.js, WebRTC, Realtime API | ✅ Runnable |
| [voice-agent-voicelive](./voice-agent-voicelive) | Windows local voice assistant on Azure Voice Live: browser console, device control, camera understanding | Node.js, Python, Voice Live | ✅ Runnable |
| [voiceplayground](./voiceplayground) | Compare Azure speech recognition, translation and live voice agents: microphone input, turn detection, noise profiles, accuracy and latency | Python, React, Azure Speech, Azure OpenAI, Foundry Voice Agents | ✅ Runnable |
| [meeting-summary](./meeting-summary) | Meeting assistant: Azure Speech Fast Transcription plus GPT analysis for transcripts, images and summaries | Python, Streamlit, Azure Speech | ✅ Runnable |
| [speech-to-text](./speech-to-text) | Azure Speech SDK experiments: continuous recognition, incremental text stitching, translation | Python, Speech SDK | 🧪 Experimental |

Status: ✅ Runnable · 🧪 Experimental · 📦 Archived

## Project notes

- **voice-agent-realtime**: the frontend connects to a Realtime session over WebRTC, and the backend handles Azure auth and the tool APIs. Includes weather, AI news and game-guide tool examples.
- **voice-agent-voicelive**: Node.js orchestrates the local APIs; Python handles volume control, Windows actions and camera understanding from the latest three frames.
- **meeting-summary**: copy `.env.sample` to `.env` and fill in your Azure OpenAI and Speech settings.
- **voiceplayground**: copy `.env.example` to `.env` and `config/engines.example.yaml` to `config/engines.yaml` inside the project folder. Keep credentials and recorded audio local.
- **speech-to-text**: low-level validation scripts. Set your key, region and local audio path in the script before running.

## Conventions

- Each project folder has its own `README.md`, except `speech-to-text`, which is configured in the script.
- Secrets are never committed. Use each project's `.env.sample` or `.env.example` as a template.

## License

[MIT](./LICENSE)
