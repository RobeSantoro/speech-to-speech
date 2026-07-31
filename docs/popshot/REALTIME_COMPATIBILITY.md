# OpenAI Realtime compatibility boundary

The only public transport promised by this project is a WebSocket at `/v1/realtime`. Messages are JSON text frames; audio bytes are Base64-encoded inside events. The checked-in fixtures under `contracts/openai-realtime/` exercise the minimum subset selected from the current upstream implementation.

Supported client event families at this stage are `session.update`, `input_audio_buffer.append`, `conversation.item.create`, `response.create`, and `response.cancel`. The server subset includes session lifecycle, VAD speech boundaries, transcription events, response lifecycle, text/audio deltas, audio completion, function-call completion, and errors. See `popshot_realtime.realtime_contract` for the exact allowlists.

This is a compatibility target, not a claim that the implementation is OpenAI or that every Realtime API feature is supported. Unknown event types must fail explicitly. Extensions must not reuse OpenAI-owned event names with incompatible shapes.

Current upstream code already provides the router and event translation. Step 2 will exercise it against a real OpenAI SDK client and the selected local pipeline. The authoritative external references to re-check then are the [WebSocket guide](https://developers.openai.com/api/docs/guides/realtime-websocket#sending-and-receiving-events), [client events](https://developers.openai.com/api/reference/resources/realtime/client-events), and [server events](https://developers.openai.com/api/reference/resources/realtime/server-events).
