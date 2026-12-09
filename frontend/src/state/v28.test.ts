import { beforeEach, describe, expect, it } from 'vitest';
import { ANSWER_STYLES, readStyle, requestOptions, useChatOptions } from './chatOptions';

describe('chat box options (SPEC §39)', () => {
  beforeEach(() => {
    useChatOptions.setState({ web: false, style: 'normal' });
  });
  it('sends web only when the toggle is on and web access is set up', () => {
    expect(requestOptions({ web: true, style: 'normal' }, true)).toEqual({ web: true, answer_style: 'normal' });
    expect(requestOptions({ web: true, style: 'deep' }, false)).toEqual({ web: false, answer_style: 'deep' });
    expect(requestOptions({ web: false, style: 'short' }, true)).toEqual({ web: false, answer_style: 'short' });
  });
  it('offers short, normal and deep dive, normal by default', () => {
    expect(ANSWER_STYLES.map((s) => s.id)).toEqual(['short', 'normal', 'deep']);
    expect(readStyle(null)).toBe('normal');
    expect(readStyle('huge')).toBe('normal');
    expect(readStyle('deep')).toBe('deep');
    expect(useChatOptions.getState().web).toBe(false);
  });
  it('remembers the choice', () => {
    useChatOptions.getState().setWeb(true);
    useChatOptions.getState().setStyle('deep');
    expect(useChatOptions.getState()).toMatchObject({ web: true, style: 'deep' });
  });
});
