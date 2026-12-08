import { describe, expect, it } from 'vitest';
import { liveBadge, liveContextFrom } from './office';

const active = {
  available: true,
  primary: 'excel' as const,
  label: 'Q3_Tracker.xlsx (Sheet1)',
  apps: { excel: { open: true, title: 'Q3_Tracker.xlsx', sheet: 'Sheet1', selection: 'A2:E5' } },
};

describe('live office context', () => {
  it('builds the chat context from the primary app', () => {
    expect(liveContextFrom(active)).toEqual({
      app: 'excel',
      title: 'Q3_Tracker.xlsx',
      label: 'Q3_Tracker.xlsx (Sheet1)',
      sheet: 'Sheet1',
      selection: 'A2:E5',
      slide: undefined,
    });
    expect(liveBadge(active)).toBe('Live: Q3_Tracker.xlsx (Sheet1)');
  });
  it('is empty when nothing is open', () => {
    expect(liveContextFrom({ available: true, primary: null, label: null, apps: {} })).toBeNull();
    expect(liveContextFrom({ available: true, primary: 'excel', label: 'Excel (nothing open)', apps: { excel: { open: true, title: null } } })).toBeNull();
    expect(liveBadge(null)).toBeNull();
  });
});
