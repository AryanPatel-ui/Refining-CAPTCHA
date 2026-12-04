let scriptPromise;

function loadScript() {
  if (!scriptPromise) {
    scriptPromise = new Promise((resolve, reject) => {
      const script = document.createElement("script");
      script.src = "https://challenges.cloudflare.com/turnstile/v0/api.js?render=explicit";
      script.async = true;
      script.onload = resolve;
      script.onerror = () => reject(new Error("Verification could not load."));
      document.head.append(script);
    });
  }
  return scriptPromise;
}

export async function setupTurnstile(container, siteKey, action) {
  if (!siteKey) return null;
  await loadScript();
  let token = null;
  const widget = window.turnstile.render(container, {
    sitekey: siteKey,
    action,
    callback: value => { token = value; },
    "expired-callback": () => { token = null; },
    "error-callback": () => { token = null; }
  });
  return {
    getToken: () => token,
    reset: () => { token = null; window.turnstile.reset(widget); },
    remove: () => window.turnstile.remove(widget)
  };
}
