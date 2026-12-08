import { ExternalLink } from "lucide-react";

/**
 * Official app store listings.
 *
 * - Google Play: com.clipsync
 * - Microsoft Store: 9NM290667HZM
 */
export const GOOGLE_PLAY_URL = "https://play.google.com/store/apps/details?id=com.clipsync";
export const MICROSOFT_STORE_URL = "https://apps.microsoft.com/detail/9NM290667HZM";

export function PlayIcon() {
  return (
    <svg viewBox="0 0 24 24" className="h-5 w-5 shrink-0" aria-hidden="true">
      <path
        fill="currentColor"
        d="M3.6 2.3a1.5 1.5 0 0 0-.6 1.2v17a1.5 1.5 0 0 0 .6 1.2l.1.1 9.5-9.5v-.2L3.7 2.2l-.1.1Zm12.8 12.9-3.2-3.2v-.2l3.2-3.2.1.1 3.7 2.1c1.1.6 1.1 1.6 0 2.2l-3.7 2.1-.1.1Zm-.1.1-3.1-3.1L4 21.4c.4.4 1 .4 1.7 0l10.6-6.1ZM16.3 8.7 5.7 2.6c-.7-.4-1.3-.4-1.7 0l9.2 9.2 3.1-3.1Z"
      />
    </svg>
  );
}

export function MicrosoftIcon() {
  return (
    <svg viewBox="0 0 24 24" className="h-5 w-5 shrink-0" aria-hidden="true">
      <path fill="currentColor" d="M3 3h8.5v8.5H3V3Zm9.5 0H21v8.5h-8.5V3ZM3 12.5h8.5V21H3v-8.5Zm9.5 0H21V21h-8.5v-8.5Z" />
    </svg>
  );
}

export const STORE_LINKS = [
  { name: "Google Play", caption: "Android", url: GOOGLE_PLAY_URL, Icon: PlayIcon },
  { name: "Microsoft Store", caption: "Windows 10 / 11", url: MICROSOFT_STORE_URL, Icon: MicrosoftIcon },
] as const;

export function StoreBadges({ className = "" }: { className?: string }) {
  return (
    <ul className={`flex flex-wrap items-center gap-3 ${className}`} aria-label="App stores">
      {STORE_LINKS.map(({ name, caption, url, Icon }) => (
        <li key={name}>
          <a
            href={url}
            target="_blank"
            rel="noopener noreferrer"
            className="card-inner focus-ring inline-flex items-center gap-3 px-4 py-2.5 text-slate-800 transition-colors hover:border-blue-400 hover:text-blue-700 dark:text-slate-100 dark:hover:border-blue-500 dark:hover:text-blue-400"
          >
            <Icon />
            <span className="flex flex-col text-left leading-tight">
              <span className="text-[11px] uppercase tracking-wide text-slate-500 dark:text-slate-400">
                Get it on · {caption}
              </span>
              <span className="text-sm font-medium text-slate-950 dark:text-white">{name}</span>
            </span>
            <ExternalLink className="h-3.5 w-3.5 text-slate-400" aria-hidden="true" />
          </a>
        </li>
      ))}
    </ul>
  );
}
