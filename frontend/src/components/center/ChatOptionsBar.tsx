/** v2.8 (SPEC §39): 🌐 Web toggle and answer length, under the chat box. v2.10 (SPEC §42): the Visual toggle. */
import { useApp } from '../../state/app';
import { ANSWER_STYLES, useChatOptions } from '../../state/chatOptions';
import { useUi } from '../../state/ui';
import { visualSettings } from '../../state/visualGuard';

export function ChatOptionsBar() {
  const { web, style, setWeb, setStyle, visual, setVisual } = useChatOptions();
  const webReady = useApp((s) => Boolean(s.settings?.web?.enabled));
  const openSettings = useUi((s) => s.setSettingsOpen);
  const on = web && webReady;
  const visualAllowed = useApp((s) => visualSettings(s.settings).enabled);
  const vOn = visual && visualAllowed;
  return (
    <span className="inline-flex shrink-0 items-center gap-2">
      <button
        className={`inline-flex items-center gap-1 whitespace-nowrap rounded-full border px-2 py-0.5 ${
          on ? 'border-sky-300 bg-sky-50 text-sky-700' : 'border-slate-200 text-slate-500 hover:bg-slate-50'
        }`}
        aria-pressed={on}
        aria-label="Web search"
        title={
          webReady
            ? on
              ? 'Web search on: the assistant may search and read the allowed web sites for this message'
              : 'Web search off: no web sites are searched or read'
            : 'Web access is not set up — turn it on in Settings → Connected'
        }
        onClick={() => (webReady ? setWeb(!web) : openSettings(true))}
      >
        🌐 {on ? 'Web on' : 'Web off'}
      </button>
      <button
        className={`inline-flex items-center gap-1 whitespace-nowrap rounded-full border px-2 py-0.5 ${
          vOn ? 'border-amber-300 bg-amber-50 text-amber-800' : 'border-slate-200 text-slate-500 hover:bg-slate-50'
        }`}
        aria-pressed={vOn}
        aria-label="Visual mode"
        title={
          !visualAllowed
            ? 'Visual mode is turned off — see Settings → Visual mode (or your IT policy)'
            : vOn
              ? 'Visual on: the assistant may open a visible browser or click in desktop apps for this message (press Esc twice to stop)'
              : 'Background (default): the assistant works through files and Office in the background, without moving your mouse'
        }
        onClick={() => (visualAllowed ? setVisual(!visual) : openSettings(true))}
      >
        🖱️ {vOn ? 'Visual on' : 'Visual off'}
      </button>
      <span role="radiogroup" aria-label="Answer length" className="inline-flex overflow-hidden rounded-full border border-slate-200">
        {ANSWER_STYLES.map((s) => (
          <button
            key={s.id}
            role="radio"
            aria-checked={style === s.id}
            title={s.hint}
            className={`whitespace-nowrap px-2 py-0.5 ${style === s.id ? 'bg-slate-900 text-surface' : 'text-slate-500 hover:bg-slate-50'}`}
            onClick={() => setStyle(s.id)}
          >
            {s.label}
          </button>
        ))}
      </span>
    </span>
  );
}
