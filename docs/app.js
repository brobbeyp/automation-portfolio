"use strict";

// Contact alias assembled at runtime so static HTML contains no raw mailto string.
const CONTACT_PARTS = ["cp3ab6uem", "mozmail.com"];

function contactAddress() {
  return CONTACT_PARTS.join("@");
}

function setStatus(message) {
  const el = document.getElementById("copy-status");
  if (!el) return;
  el.textContent = message;
  window.clearTimeout(setStatus.timer);
  setStatus.timer = window.setTimeout(() => {
    el.textContent = "";
  }, 4000);
}

async function copyEmail() {
  const address = contactAddress();
  try {
    await navigator.clipboard.writeText(address);
    setStatus(`Copied ${address} to clipboard.`);
  } catch {
    setStatus(`Contact email: ${address}`);
  }
}

function openEmail() {
  window.location.href = `mailto:${contactAddress()}`;
}

function createCard(item) {
  const card = document.createElement("article");
  card.className = "project-card";

  const title = document.createElement("h3");
  title.textContent = item.title;

  const tags = document.createElement("p");
  tags.className = "meta-tags";
  tags.textContent = item.tags;

  const summary = document.createElement("p");
  summary.textContent = item.summary;

  const footer = document.createElement("div");
  footer.className = "project-card-footer";

  const link = document.createElement("a");
  link.href = item.href;
  link.target = "_blank";
  link.rel = "noopener noreferrer";
  link.textContent = `${item.linkLabel} →`;

  const note = document.createElement("span");
  note.className = "project-card-note";
  note.textContent = item.note;

  footer.append(link, note);
  card.append(title, tags, summary, footer);
  return card;
}

async function loadProjects() {
  const toolsGrid = document.getElementById("tools-grid");
  const skillsGrid = document.getElementById("skills-grid");
  if (!toolsGrid || !skillsGrid) return;

  try {
    const response = await fetch("projects.json");
    if (!response.ok) throw new Error("Failed to load projects.json");
    const data = await response.json();
    for (const item of data.tools || []) toolsGrid.append(createCard(item));
    for (const item of data.skills || []) skillsGrid.append(createCard(item));
  } catch {
    const fallback = document.createElement("p");
    fallback.className = "noscript-note";
    fallback.textContent = "Could not load project cards. Browse all projects on GitHub.";
    toolsGrid.append(fallback);
  }
}

function setupDemoModal() {
  const dialog = document.getElementById("demo-dialog");
  const video = document.getElementById("demo-video");
  const closeBtn = document.getElementById("close-demo-btn");
  const openers = [
    document.getElementById("open-demo-hero"),
    document.getElementById("open-demo-card"),
  ].filter(Boolean);

  if (!dialog) return;

  const openModal = () => {
    if (typeof dialog.showModal === "function") {
      dialog.showModal();
    } else {
      window.open(
        "https://github.com/brobbeyp/automation-portfolio/blob/main/projects/workspace-voice/docs/demo.mp4",
        "_blank",
        "noopener,noreferrer"
      );
    }
  };

  const closeModal = () => {
    if (video) video.pause();
    if (dialog.open) dialog.close();
  };

  for (const btn of openers) btn.addEventListener("click", openModal);
  if (closeBtn) closeBtn.addEventListener("click", closeModal);
  dialog.addEventListener("close", () => {
    if (video) video.pause();
  });
  dialog.addEventListener("click", (event) => {
    if (event.target === dialog) closeModal();
  });
}

function init() {
  const emailBtn = document.getElementById("contact-email-btn");
  const copyBtn = document.getElementById("copy-email-btn");
  const footerCopyBtn = document.getElementById("footer-copy-email");

  if (emailBtn) emailBtn.addEventListener("click", openEmail);
  if (copyBtn) copyBtn.addEventListener("click", copyEmail);
  if (footerCopyBtn) footerCopyBtn.addEventListener("click", copyEmail);

  setupDemoModal();
  loadProjects();
}

init();
