// Content Script for Web-Bot Automation Bridge
// Executes directly within page execution context, completely bypassing external CDP Runtime.evaluate restrictions.

console.log("[Web-Bot Content] Script injected successfully.");

chrome.runtime.onMessage.addListener((request, sender, sendResponse) => {
  if (request.action === "inject_message") {
    const text = request.text || "";
    const autoSend = request.send !== false;
    const success = injectTextIntoComposer(text, autoSend);
    sendResponse({ ok: success, length: text.length });
  }
  return true;
});

function injectTextIntoComposer(text, autoSend) {
  const isChatGPT = window.location.hostname.includes("chatgpt.com");
  const isGemini = window.location.hostname.includes("gemini.google.com");

  if (isChatGPT) {
    const composer = document.querySelector('div[contenteditable="true"].ProseMirror') ||
                     document.querySelector('#prompt-textarea') ||
                     document.querySelector('textarea');
    if (!composer) return false;

    composer.focus();
    // Native synthetic InputEvent directly updates ProseMirror transaction state
    const inputEvent = new InputEvent("beforeinput", {
      bubbles: true,
      cancelable: true,
      inputType: "insertText",
      data: text
    });
    composer.dispatchEvent(inputEvent);

    if (composer.tagName.toLowerCase() === "textarea") {
      composer.value = text;
      composer.dispatchEvent(new Event("input", { bubbles: true }));
    }

    if (autoSend) {
      setTimeout(() => {
        const sendBtn = document.querySelector('button[data-testid="send-button"]') ||
                        document.querySelector('button[aria-label*="Send"]');
        if (sendBtn && !sendBtn.disabled) {
          sendBtn.click();
        } else {
          composer.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", code: "Enter", keyCode: 13, bubbles: true }));
        }
      }, 50);
    }
    return true;
  }

  if (isGemini) {
    const qlEditor = document.querySelector('rich-textarea div.ql-editor') ||
                     document.querySelector('div.ql-editor') ||
                     document.querySelector('div[contenteditable="true"]');
    if (!qlEditor) return false;

    qlEditor.focus();
    // Quill DOM insertion
    const p = document.createElement("p");
    p.textContent = text;
    qlEditor.innerHTML = "";
    qlEditor.appendChild(p);

    qlEditor.dispatchEvent(new Event("input", { bubbles: true }));

    if (autoSend) {
      setTimeout(() => {
        const sendBtn = document.querySelector('button.send-button') ||
                        document.querySelector('button[aria-label*="Send"]') ||
                        document.querySelector('button[aria-label*="发送"]');
        if (sendBtn && !sendBtn.disabled) {
          sendBtn.click();
        } else {
          qlEditor.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", code: "Enter", keyCode: 13, bubbles: true }));
        }
      }, 50);
    }
    return true;
  }

  return false;
}
