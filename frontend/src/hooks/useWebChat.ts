import { useCallback, useEffect, useRef, useState } from "react";

export type ChatMessage = {
  id: string;
  role: "customer" | "assistant" | "human_agent";
  text: string;
};

type ConnectionStatus = "connecting" | "open" | "closed";

/** What the agent is doing right now, sent by the worker while it works.
 * The reply itself is never streamed token by token: it is only sent after
 * the verify groundedness check, so it arrives whole in one "reply" frame. */
export type AgentProgress = {
  stage: string;
  agent: string | null;
  label: string;
};

type Frame =
  | { type: "progress"; stage: string; agent?: string | null; label: string }
  | { type?: "reply"; role?: "assistant" | "human_agent"; text: string };

// The server's "not signed in" close code (backend/app/ingress/web.py)
const WS_NOT_SIGNED_IN = 4401;

// A run that goes quiet this long has stalled or been handed to a person -
// stop showing a stale "Checking your order".
const PROGRESS_IDLE_MS = 30_000;

/** What just happened in the chat, for a page that shows more than the chat
 * itself (the run panel on /demo). */
export type ChatActivity =
  | { kind: "sent" }
  | { kind: "progress"; progress: AgentProgress }
  | { kind: "reply" };

type Options = {
  history: ChatMessage[];
  loadHistory: () => Promise<ChatMessage[]>;
  onSignedOut: () => void;
  onActivity?: (activity: ChatActivity) => void;
};

/** Owns the WebSocket connection to /channels/web/ws. The server knows the
 * customer from the session cookie. Reconnects after a short fixed wait if the
 * connection drops.
 *
 * `history` seeds the message list, read once on mount. The WS only forwards
 * new replies, so after a dropped connection `loadHistory` fetches whatever
 * arrived in the gap. */
export function useWebChat({ history, loadHistory, onSignedOut, onActivity }: Options) {
  const [messages, setMessages] = useState<ChatMessage[]>(() => history);
  const [status, setStatus] = useState<ConnectionStatus>("connecting");
  const [progress, setProgress] = useState<AgentProgress | null>(null);
  const socketRef = useRef<WebSocket | null>(null);
  const idleTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const callbacks = useRef({ loadHistory, onSignedOut, onActivity });
  useEffect(() => {
    callbacks.current = { loadHistory, onSignedOut, onActivity };
  });

  useEffect(() => {
    let cancelled = false;

    function clearIdle() {
      if (idleTimer.current) clearTimeout(idleTimer.current);
      idleTimer.current = null;
    }

    function connect(isReconnect = false) {
      const protocol = window.location.protocol === "https:" ? "wss" : "ws";
      const socket = new WebSocket(`${protocol}://${window.location.host}/channels/web/ws`);
      socketRef.current = socket;
      setStatus("connecting");
      clearIdle();
      setProgress(null);

      socket.onopen = () => {
        setStatus("open");
        if (!isReconnect) return;
        callbacks.current
          .loadHistory()
          .then((latest) => {
            if (!cancelled) setMessages(latest);
          })
          .catch(() => {}); // keep what is on screen
      };

      socket.onmessage = (event) => {
        let frame: Frame;
        try {
          frame = JSON.parse(event.data) as Frame;
        } catch {
          return;
        }
        if (frame.type === "progress") {
          const step = { stage: frame.stage, agent: frame.agent ?? null, label: frame.label };
          setProgress(step);
          callbacks.current.onActivity?.({ kind: "progress", progress: step });
          clearIdle();
          idleTimer.current = setTimeout(() => setProgress(null), PROGRESS_IDLE_MS);
          return;
        }
        // Frames with no "type" are the pre-progress reply shape.
        if (typeof frame.text !== "string") return;
        clearIdle();
        setProgress(null);
        setMessages((prev) => [
          ...prev,
          { id: crypto.randomUUID(), role: frame.role ?? "assistant", text: frame.text },
        ]);
        callbacks.current.onActivity?.({ kind: "reply" });
      };

      socket.onclose = (event) => {
        // A socket closed by cleanup (StrictMode remount, session change) can
        // report its close after the new socket has opened - ignore it.
        if (cancelled) return;
        if (event.code === WS_NOT_SIGNED_IN) {
          callbacks.current.onSignedOut();
          return;
        }
        setStatus("closed");
        setTimeout(() => {
          if (!cancelled) connect(true);
        }, 1500);
      };
    }

    connect();
    return () => {
      cancelled = true;
      clearIdle();
      socketRef.current?.close();
    };
  }, []);

  const sendMessage = useCallback((text: string) => {
    const trimmed = text.trim();
    if (!trimmed || socketRef.current?.readyState !== WebSocket.OPEN) return;

    setMessages((prev) => [...prev, { id: crypto.randomUUID(), role: "customer", text: trimmed }]);
    socketRef.current.send(JSON.stringify({ text: trimmed }));
    callbacks.current.onActivity?.({ kind: "sent" });
  }, []);

  // The reply to a voice note arrives the same way a typed message's reply
  // does - over the WS pub/sub channel already wired above - so this only
  // needs to upload the recording and show its transcript optimistically.
  const sendVoiceNote = useCallback(
    async (blob: Blob) => {
      const form = new FormData();
      form.append("file", blob, "voice-note.webm");

      const response = await fetch("/channels/voice/upload", { method: "POST", body: form });
      if (!response.ok) {
        throw new Error(`voice upload failed (${response.status})`);
      }
      const data = (await response.json()) as { transcript: string };
      setMessages((prev) => [
        ...prev,
        { id: crypto.randomUUID(), role: "customer", text: data.transcript },
      ]);
      callbacks.current.onActivity?.({ kind: "sent" });
    },
    [],
  );

  return { messages, status, progress, sendMessage, sendVoiceNote };
}
