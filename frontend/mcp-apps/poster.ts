export function canonicalPoster(key: number, url?: string | null) {
  const expected = `https://plexintel.kabolly.com/api/posters/${key}?w=180`
  return url === expected ? expected : null
}

const posterPlaceholder = (frame: HTMLElement, title: string) => {
  frame.replaceChildren();
  const placeholder = document.createElement("div");
  placeholder.className = "poster-placeholder";
  placeholder.setAttribute("role", "img");
  placeholder.setAttribute("aria-label", `Poster unavailable for ${title}`);
  placeholder.textContent = "No poster";
  frame.appendChild(placeholder);
};

export const createPoster = (item: { title: string, poster_url: string | null }) => {
  const frame = document.createElement("div");
  frame.className = "poster-frame";
  const title = item.title || "Untitled";
  if (!item.poster_url) {
    posterPlaceholder(frame, title);
    return frame;
  }

  const image = document.createElement("img");
  image.referrerPolicy = "no-referrer";
  image.loading = "lazy";
  image.decoding = "async";
  image.alt = `Poster for ${title}`;
  image.addEventListener("error", () => posterPlaceholder(frame, title), { once: true });
  image.src = String(item.poster_url);
  frame.appendChild(image);
  return frame;
};
