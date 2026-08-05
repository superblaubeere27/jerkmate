import { mount } from 'svelte';

import './app.css';
import App from './App.svelte';
import { initTheme } from './lib/theme';

// Apply the saved/system theme before mounting so the UI never flashes.
initTheme();

const target = document.getElementById('app');

if (!target) {
  throw new Error('Mount target #app was not found in index.html');
}

mount(App, { target });
