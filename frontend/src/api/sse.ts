// Minimal Server-Sent Events parser that works over fetch() ReadableStreams,
// so we can POST and send auth headers (EventSource can do neither).

export interface SseEvent {
  event: string;
  data: string;
  id?: string;
}

export class SseParser {
  private buffer = '';
  private eventName = '';
  private dataLines: string[] = [];
  private lastId: string | undefined;

  /** Feed a decoded text chunk; returns any complete events. */
  push(chunk: string): SseEvent[] {
    this.buffer += chunk;
    const out: SseEvent[] = [];
    let idx: number;
    // Process complete lines only; keep trailing partial line in the buffer.
    while ((idx = this.findLineEnd()) !== -1) {
      let line = this.buffer.slice(0, idx);
      // consume terminator (\r\n, \n or \r)
      let consumed = idx + 1;
      if (this.buffer[idx] === '\r' && this.buffer[idx + 1] === '\n') consumed = idx + 2;
      this.buffer = this.buffer.slice(consumed);
      if (line.endsWith('\r')) line = line.slice(0, -1);
      const ev = this.processLine(line);
      if (ev) out.push(ev);
    }
    return out;
  }

  /** Flush any pending event at end of stream. */
  end(): SseEvent[] {
    const out: SseEvent[] = [];
    if (this.buffer.length) {
      const ev = this.processLine(this.buffer);
      this.buffer = '';
      if (ev) out.push(ev);
    }
    const ev = this.dispatch();
    if (ev) out.push(ev);
    return out;
  }

  private findLineEnd(): number {
    for (let i = 0; i < this.buffer.length; i++) {
      const c = this.buffer[i];
      if (c === '\n') return i;
      if (c === '\r') {
        // A lone \r at the very end might be the first half of \r\n — wait for more data.
        if (i === this.buffer.length - 1) return -1;
        return i;
      }
    }
    return -1;
  }

  private processLine(line: string): SseEvent | null {
    if (line === '') return this.dispatch();
    if (line.startsWith(':')) return null; // comment / heartbeat
    const colon = line.indexOf(':');
    let field: string;
    let value: string;
    if (colon === -1) {
      field = line;
      value = '';
    } else {
      field = line.slice(0, colon);
      value = line.slice(colon + 1);
      if (value.startsWith(' ')) value = value.slice(1);
    }
    switch (field) {
      case 'event':
        this.eventName = value;
        break;
      case 'data':
        this.dataLines.push(value);
        break;
      case 'id':
        this.lastId = value;
        break;
      default:
        break; // retry and unknown fields ignored
    }
    return null;
  }

  private dispatch(): SseEvent | null {
    if (this.dataLines.length === 0 && !this.eventName) return null;
    const ev: SseEvent = {
      event: this.eventName || 'message',
      data: this.dataLines.join('\n'),
      id: this.lastId,
    };
    this.eventName = '';
    this.dataLines = [];
    return ev;
  }
}

/** Reads an SSE response body and invokes onEvent with parsed JSON data. */
export async function readSse(
  res: Response,
  onEvent: (event: string, data: any) => void,
  signal?: AbortSignal,
): Promise<void> {
  if (!res.body) throw new Error('Response has no body');
  const reader = res.body.getReader();
  const decoder = new TextDecoder();
  const parser = new SseParser();
  const emit = (evs: SseEvent[]) => {
    for (const ev of evs) {
      let data: any = ev.data;
      try {
        data = ev.data ? JSON.parse(ev.data) : {};
      } catch {
        /* keep raw string */
      }
      onEvent(ev.event, data);
    }
  };
  try {
    for (;;) {
      if (signal?.aborted) break;
      const { done, value } = await reader.read();
      if (done) break;
      emit(parser.push(decoder.decode(value, { stream: true })));
    }
    emit(parser.push(decoder.decode()));
    emit(parser.end());
  } finally {
    try {
      reader.releaseLock();
    } catch {
      /* ignore */
    }
  }
}
