import { describe, expect, it } from 'vitest';
import { SseParser, readSse } from './sse';

describe('SseParser', () => {
  it('parses a simple event', () => {
    const p = new SseParser();
    const evs = p.push('event: run.started\ndata: {"model":"local"}\n\n');
    expect(evs).toEqual([{ event: 'run.started', data: '{"model":"local"}', id: undefined }]);
  });

  it('handles chunk boundaries split mid-line and mid-terminator', () => {
    const p = new SseParser();
    const full = 'event: message.delta\r\ndata: {"text":"Hel"}\r\n\r\nevent: message.delta\r\ndata: {"text":"lo"}\r\n\r\n';
    const out = [];
    for (const ch of full) out.push(...p.push(ch));
    expect(out.map((e) => e.data)).toEqual(['{"text":"Hel"}', '{"text":"lo"}']);
    expect(out.every((e) => e.event === 'message.delta')).toBe(true);
  });

  it('returns multiple events from one chunk', () => {
    const p = new SseParser();
    const evs = p.push('event: a\ndata: 1\n\nevent: b\ndata: 2\n\nevent: c\ndata: 3\n\n');
    expect(evs.map((e) => e.event)).toEqual(['a', 'b', 'c']);
  });

  it('ignores comments / heartbeats', () => {
    const p = new SseParser();
    const evs = p.push(': ping\n\n: ping\nevent: x\ndata: {}\n\n');
    expect(evs).toHaveLength(1);
    expect(evs[0].event).toBe('x');
  });

  it('joins multi-line data and defaults event name', () => {
    const p = new SseParser();
    const evs = p.push('data: line1\ndata: line2\n\n');
    expect(evs[0]).toMatchObject({ event: 'message', data: 'line1\nline2' });
  });

  it('flushes a trailing event without blank line at end()', () => {
    const p = new SseParser();
    expect(p.push('event: done\ndata: {"ok":true}')).toEqual([]);
    const evs = p.end();
    expect(evs).toHaveLength(1);
    expect(evs[0].data).toBe('{"ok":true}');
  });
});

describe('readSse', () => {
  it('decodes a streamed Response into JSON events', async () => {
    const enc = new TextEncoder();
    const parts = ['event: tool.call\nda', 'ta: {"call_id":"c1"', '}\n\n: ping\n\nevent: run.completed\ndata: {}\n\n'];
    const body = new ReadableStream<Uint8Array>({
      start(ctrl) {
        for (const p of parts) ctrl.enqueue(enc.encode(p));
        ctrl.close();
      },
    });
    const got: [string, any][] = [];
    await readSse(new Response(body), (e, d) => got.push([e, d]));
    expect(got).toEqual([
      ['tool.call', { call_id: 'c1' }],
      ['run.completed', {}],
    ]);
  });
});
