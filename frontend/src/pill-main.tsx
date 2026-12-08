import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
import { Pill } from './Pill';
import './index.css';
import { initTheme } from './theme';

initTheme();

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <Pill />
  </StrictMode>,
);
