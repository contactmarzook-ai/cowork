import { useEffect, useRef, useState } from 'react';
import { api, errMsg } from '../../api/client';
import { fmtSeconds, MIN_RECORD_MS, recorderMime } from '../../state/dictation';

type Phase = 'idle' | 'recording' | 'transcribing';

/**
 * Push-to-talk (SPEC §33.2): hold the mic (mouse or Space/Enter while focused) and speak; let go to type it.
 * A short tap toggles hands-free recording instead (tap again to stop). Audio is transcribed by the local
 * Whisper model and deleted at once.
 */
export function DictationButton({
  onText,
  onError,
  disabled,
  compact,
}: {
  onText: (text: string) => void;
  onError: (message: string) => void;
  disabled?: boolean;
  compact?: boolean;
}) {
  const [phase, setPhase] = useState<Phase>('idle');
  const [elapsed, setElapsed] = useState(0);
  const rec = useRef<MediaRecorder | null>(null);
  const chunks = useRef<Blob[]>([]);
  const startedAt = useRef(0);
  const holding = useRef(false);
  const handsFree = useRef(false);

  useEffect(() => {
    if (phase !== 'recording') return;
    const t = setInterval(() => setElapsed(Date.now() - startedAt.current), 250);
    return () => clearInterval(t);
  }, [phase]);

  useEffect(() => () => rec.current?.stream.getTracks().forEach((t) => t.stop()), []);

  const start = async () => {
    if (phase !== 'idle' || disabled) return;
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true } });
      const mime = recorderMime((t) => typeof MediaRecorder !== 'undefined' && MediaRecorder.isTypeSupported(t));
      const r = new MediaRecorder(stream, mime ? { mimeType: mime } : undefined);
      chunks.current = [];
      r.ondataavailable = (e) => e.data.size && chunks.current.push(e.data);
      r.onstop = () => void finish(r);
      rec.current = r;
      startedAt.current = Date.now();
      setElapsed(0);
      r.start(250);
      setPhase('recording');
    } catch (e) {
      onError(`Microphone not available: ${errMsg(e)}`);
    }
  };

  const stop = () => {
    const r = rec.current;
    if (r && r.state !== 'inactive') r.stop();
  };

  const finish = async (r: MediaRecorder) => {
    r.stream.getTracks().forEach((t) => t.stop());
    rec.current = null;
    const ms = Date.now() - startedAt.current;
    if (ms < MIN_RECORD_MS || chunks.current.length === 0) {
      setPhase('idle');
      return;
    }
    setPhase('transcribing');
    try {
      const out = await api.dictate(new Blob(chunks.current, { type: r.mimeType || 'audio/webm' }));
      if (out.text) onText(out.text);
      else onError('No speech was heard — try again a little closer to the microphone.');
    } catch (e) {
      onError(errMsg(e));
    } finally {
      setPhase('idle');
    }
  };

  // press-and-hold = push-to-talk; a quick tap = hands-free until the next tap
  const down = () => {
    if (phase === 'recording' && handsFree.current) {
      handsFree.current = false;
      stop();
      return;
    }
    holding.current = true;
    void start();
  };
  const up = () => {
    if (!holding.current) return;
    holding.current = false;
    if (Date.now() - startedAt.current < MIN_RECORD_MS) {
      handsFree.current = true; // a tap: keep listening
      return;
    }
    stop();
  };

  const label =
    phase === 'recording' ? `Listening ${fmtSeconds(elapsed)} — release to type it` : phase === 'transcribing' ? 'Typing what you said…' : 'Hold to talk (offline)';
  return (
    <button
      type="button"
      className={`relative shrink-0 rounded-full ${compact ? 'h-7 w-7 text-sm' : 'h-9 w-9'} ${
        phase === 'recording'
          ? 'bg-red-500 text-white shadow-[0_0_0_4px_rgba(239,68,68,0.25)]'
          : phase === 'transcribing'
            ? 'bg-slate-100 text-slate-400'
            : 'text-slate-500 hover:bg-slate-100 hover:text-slate-700'
      }`}
      aria-label="Dictate"
      aria-pressed={phase === 'recording'}
      title={label}
      disabled={disabled || phase === 'transcribing'}
      onPointerDown={(e) => {
        e.preventDefault();
        down();
      }}
      onPointerUp={up}
      onPointerLeave={() => phase === 'recording' && !handsFree.current && up()}
      onKeyDown={(e) => {
        if ((e.key === ' ' || e.key === 'Enter') && !e.repeat) {
          e.preventDefault();
          down();
        }
      }}
      onKeyUp={(e) => (e.key === ' ' || e.key === 'Enter') && up()}
    >
      {phase === 'transcribing' ? '…' : '🎙'}
      {phase === 'recording' && !compact && (
        <span className="absolute -top-6 left-1/2 -translate-x-1/2 whitespace-nowrap rounded bg-red-500 px-1.5 text-[10px] text-white">
          {fmtSeconds(elapsed)}
        </span>
      )}
    </button>
  );
}
