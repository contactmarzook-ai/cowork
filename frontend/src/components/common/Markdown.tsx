import { Fragment, type ReactNode } from 'react';

/**
 * Minimal, safe Markdown renderer for assistant replies. Builds React elements only
 * (never injects HTML). Supports headings, paragraphs, bullet/numbered lists, tables,
 * fenced code, **bold**, *italic* and `code`.
 */
export function inline(text: string, keyBase = 'i'): ReactNode[] {
  const out: ReactNode[] = [];
  const re = /(\*\*[^*]+\*\*|`[^`]+`|\*[^*\s][^*]*\*)/g;
  let last = 0;
  let m: RegExpExecArray | null;
  let n = 0;
  while ((m = re.exec(text))) {
    if (m.index > last) out.push(text.slice(last, m.index));
    const tok = m[0];
    const k = `${keyBase}-${n++}`;
    if (tok.startsWith('**')) out.push(<strong key={k}>{tok.slice(2, -2)}</strong>);
    else if (tok.startsWith('`')) out.push(<code key={k} className="rounded bg-slate-100 px-1 py-0.5 text-[0.85em]">{tok.slice(1, -1)}</code>);
    else out.push(<em key={k}>{tok.slice(1, -1)}</em>);
    last = m.index + tok.length;
  }
  if (last < text.length) out.push(text.slice(last));
  return out;
}

type Block =
  | { t: 'h'; level: number; text: string }
  | { t: 'p'; lines: string[] }
  | { t: 'ul' | 'ol'; items: string[] }
  | { t: 'table'; rows: string[][] }
  | { t: 'code'; text: string };

export function parseBlocks(src: string): Block[] {
  const blocks: Block[] = [];
  const lines = src.replace(/\r\n/g, '\n').split('\n');
  let i = 0;
  while (i < lines.length) {
    const line = lines[i];
    const s = line.trim();
    if (!s) { i++; continue; }
    if (s.startsWith('```')) {
      const body: string[] = [];
      i++;
      while (i < lines.length && !lines[i].trim().startsWith('```')) body.push(lines[i++]);
      i++;
      blocks.push({ t: 'code', text: body.join('\n') });
      continue;
    }
    const h = /^(#{1,4})\s+(.*)$/.exec(s);
    if (h) { blocks.push({ t: 'h', level: h[1].length, text: h[2] }); i++; continue; }
    if (s.startsWith('|')) {
      const rows: string[][] = [];
      while (i < lines.length && lines[i].trim().startsWith('|')) {
        const cells = lines[i].trim().replace(/^\||\|$/g, '').split('|').map((c) => c.trim());
        if (!cells.every((c) => /^:?-{2,}:?$/.test(c) || c === '')) rows.push(cells);
        i++;
      }
      blocks.push({ t: 'table', rows });
      continue;
    }
    if (/^([-*•])\s+/.test(s) || /^\d+[.)]\s+/.test(s)) {
      const ordered = /^\d+[.)]\s+/.test(s);
      const items: string[] = [];
      while (i < lines.length && (ordered ? /^\s*\d+[.)]\s+/ : /^\s*[-*•]\s+/).test(lines[i])) {
        items.push(lines[i].trim().replace(/^([-*•]|\d+[.)])\s+/, ''));
        i++;
      }
      blocks.push({ t: ordered ? 'ol' : 'ul', items });
      continue;
    }
    const para: string[] = [];
    while (i < lines.length && lines[i].trim() && !/^(#{1,4}\s|```|\||[-*•]\s|\d+[.)]\s)/.test(lines[i].trim())) {
      para.push(lines[i].trim());
      i++;
    }
    if (!para.length) { para.push(s); i++; }
    blocks.push({ t: 'p', lines: para });
  }
  return blocks;
}

export function Markdown({ text }: { text: string }) {
  const blocks = parseBlocks(text);
  return (
    <div className="space-y-2">
      {blocks.map((b, bi) => {
        const k = `b${bi}`;
        switch (b.t) {
          case 'h':
            return <div key={k} className={b.level <= 2 ? 'pt-1 text-base font-semibold text-slate-900' : 'font-semibold text-slate-900'}>{inline(b.text, k)}</div>;
          case 'p':
            return (
              <p key={k}>
                {b.lines.map((l, li) => (
                  <Fragment key={li}>{li > 0 && <br />}{inline(l, `${k}-${li}`)}</Fragment>
                ))}
              </p>
            );
          case 'ul':
          case 'ol': {
            const Tag = b.t;
            return (
              <Tag key={k} className={`${b.t === 'ul' ? 'list-disc' : 'list-decimal'} space-y-0.5 pl-5`}>
                {b.items.map((it, ii) => <li key={ii}>{inline(it, `${k}-${ii}`)}</li>)}
              </Tag>
            );
          }
          case 'table':
            return (
              <div key={k} className="overflow-x-auto">
                <table className="min-w-full border-collapse text-xs">
                  <tbody>
                    {b.rows.map((r, ri) => (
                      <tr key={ri} className={ri === 0 ? 'bg-slate-100 font-semibold' : 'odd:bg-surface even:bg-slate-50'}>
                        {r.map((c, ci) => <td key={ci} className="border border-slate-200 px-2 py-1">{inline(c, `${k}-${ri}-${ci}`)}</td>)}
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            );
          case 'code':
            return <pre key={k} className="overflow-x-auto rounded-md bg-[#1c1b19] p-3 text-xs leading-relaxed text-[#ecebe7] dark:bg-[#141413] dark:ring-1 dark:ring-slate-200">{b.text}</pre>;
        }
      })}
    </div>
  );
}
