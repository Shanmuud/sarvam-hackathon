// Every page loads this: registering the service worker is what makes Kavalis installable.
if ('serviceWorker' in navigator) {
  window.addEventListener('load', () => {
    navigator.serviceWorker.register('/sw.js').catch((error) => console.warn('No offline page:', error));
  });
}
