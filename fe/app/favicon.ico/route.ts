const icon = `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64"><rect width="64" height="64" rx="14" fill="#102c48"/><path d="M32 10 38 26l16 6-16 6-6 16-6-16-16-6 16-6z" fill="#e3bf69"/></svg>`;

export function GET() {
  return new Response(icon, {
    headers: { "Content-Type": "image/svg+xml", "Cache-Control": "public, max-age=86400" },
  });
}
