/** Prompt Gallery (SPEC §23.4): 12 ready-made prompts in 4 categories, shown on an empty chat.
 *  `[placeholders]` mark what to fill in; the first one is selected when a card is picked. */
export interface GalleryCard {
  title: string;
  icon: string;
  prompt: string;
}
export interface GalleryCategory {
  name: string;
  cards: GalleryCard[];
}

export const GALLERY: GalleryCategory[] = [
  {
    name: 'Excel',
    cards: [
      {
        title: 'Clean & Reconcile Excel',
        icon: '📊',
        prompt:
          'Clean [workbook.xlsx]: trim spaces, fix dates and number formats, remove duplicates, then reconcile it against [bank statement.xlsx] and list every unmatched row in a new sheet.',
      },
      {
        title: 'Pivot Summary',
        icon: '📈',
        prompt: 'Summarise [sales.xlsx] by [region] and [month] in a new sheet with totals, and add a chart of the top 10.',
      },
      {
        title: 'Merge Monthly Files',
        icon: '🧩',
        prompt: 'Combine every Excel file in [folder] into one workbook with a "Source file" column, and flag rows with missing [customer ID].',
      },
    ],
  },
  {
    name: 'Documents & PDFs',
    cards: [
      {
        title: 'Extract Scanned PDFs',
        icon: '🧾',
        prompt: 'Read the scanned PDFs in [folder] (use OCR) and put [invoice number, date, vendor, total] for each one into an Excel table.',
      },
      {
        title: 'Compare Two Contracts',
        icon: '⚖️',
        prompt: 'Compare [old contract.docx] with [new contract.docx]: show what changed clause by clause and save a redline Word file.',
      },
      {
        title: 'Summarise a Report',
        icon: '📝',
        prompt: 'Summarise [report.pdf] in one page for [the leadership team]: key numbers, risks and decisions needed, saved as a Word document.',
      },
    ],
  },
  {
    name: 'Email & Meetings',
    cards: [
      {
        title: 'Draft Outlook Follow-Up',
        icon: '✉️',
        prompt: 'Draft an Outlook follow-up to [name] about [topic]: recap what we agreed, list the next steps with owners and dates, and attach [file].',
      },
      {
        title: 'Triage My Inbox',
        icon: '📥',
        prompt: 'Look at my unread emails from [today] and list the ones that need a reply from me, with a one-line suggested answer for each.',
      },
      {
        title: 'Minutes from Notes',
        icon: '🗒️',
        prompt: 'Turn [meeting notes.docx] into minutes of meeting: attendees, decisions, action items with owners and due dates, as a Word document.',
      },
    ],
  },
  {
    name: 'Presentations & Files',
    cards: [
      {
        title: 'Build Weekly Deck',
        icon: '📽️',
        prompt: 'Build a weekly status deck from [tracker.xlsx]: one slide for highlights, one for risks, one for next week, using our Brand Kit.',
      },
      {
        title: 'Organise a Folder',
        icon: '🗂️',
        prompt: 'Sort the files in [folder] into subfolders by [type and month], and rename them as [YYYY-MM-DD name]. Show me the plan first.',
      },
      {
        title: 'Find & Batch Rename',
        icon: '🔎',
        prompt: 'Find every file in [folder] that mentions [project name] and copy them into a new folder called [project pack].',
      },
    ],
  },
];

/** [start, end) of the first `[placeholder]` in `text` (brackets included), or null. */
export function firstPlaceholder(text: string): [number, number] | null {
  const m = /\[[^\][\n]+\]/.exec(text);
  return m ? [m.index, m.index + m[0].length] : null;
}
