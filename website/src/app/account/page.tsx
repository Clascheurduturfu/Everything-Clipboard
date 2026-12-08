import { pageMetadata } from "@/lib/seo";
import Link from "next/link";
import { Apple, Check, CheckCircle2, Download, ExternalLink, Laptop, Lock, Monitor, ShieldCheck, Smartphone, Terminal } from "lucide-react";
import type { LucideIcon } from "lucide-react";
import { Navbar } from "@/components/Navbar";
import { Footer } from "@/components/Footer";
import { ServerUrl } from "@/components/ServerUrl";
import { QrModalButton } from "@/components/QrModal";
import { SignInButton } from "@/components/SignInButton";
import { GOOGLE_PLAY_URL, MICROSOFT_STORE_URL, MicrosoftIcon, PlayIcon } from "@/components/StoreBadges";
import { DeleteAccountButton } from "@/components/DeleteAccountButton";
import { getAccountProfile, fulfillCheckoutSession, recoverPurchaseFromStripe } from "@/lib/entitlements";
import { getSessionUser } from "@/lib/session";

export const dynamic = "force-dynamic";

export const metadata = pageMetadata({
  title: "Account",
  description: "Your Everything Clipboard license, downloads and setup.",
  path: "/account",
  indexable: false,
});

type DownloadOs = "windows" | "macos" | "linux" | "linux-deb" | "android" | "ios";

type PlatformDownload = {
  id: string;
  label: string;
  subtitle: string;
  Icon: LucideIcon;
  store?: { label: string; url: string; StoreIcon: "microsoft" | "play" };
  direct: { os: DownloadOs; label: string; badge: string }[];
  qr?: "android" | "ios";
  note?: string;
};

const platforms: PlatformDownload[] = [
  {
    id: "windows",
    label: "Windows",
    subtitle: "Windows 10 / 11 (64-bit)",
    Icon: Monitor,
    store: { label: "Microsoft Store", url: MICROSOFT_STORE_URL, StoreIcon: "microsoft" },
    direct: [{ os: "windows", label: "Portable .zip", badge: "No install" }],
  },
  {
    id: "macos",
    label: "macOS",
    subtitle: "macOS 12 or later (Apple Silicon & Intel)",
    Icon: Laptop,
    direct: [{ os: "macos", label: "Download .dmg", badge: "DMG" }],
  },
  {
    id: "linux",
    label: "Linux",
    subtitle: "64-bit, X11 & Wayland",
    Icon: Terminal,
    direct: [
      { os: "linux-deb", label: "Debian / Ubuntu (.deb)", badge: "DEB" },
      { os: "linux", label: "Portable (.tar.gz)", badge: "Any distro" },
    ],
  },
  {
    id: "android",
    label: "Android",
    subtitle: "Android 8.0 or later",
    Icon: Smartphone,
    store: { label: "Google Play", url: GOOGLE_PLAY_URL, StoreIcon: "play" },
    direct: [{ os: "android", label: "Direct APK", badge: "APK" }],
    qr: "android",
  },
  {
    id: "ios",
    label: "iOS",
    subtitle: "iOS 15.0 or later (sideload only)",
    Icon: Apple,
    direct: [{ os: "ios", label: "Download .ipa", badge: "IPA" }],
    qr: "ios",
    note: "No App Store or TestFlight build. Install with AltStore or Sideloadly.",
  },
];

const steps = [
  {
    title: "Install the apps",
    body: "Download the app for each of your devices and open it.",
  },
  {
    title: "Set the same secret key",
    body: "Enter the same secret key in every app. It encrypts your clipboard, so pick something only you know.",
  },
  {
    title: "Copy and paste",
    body: "The apps use the official relay by default, so there is no server to enter. Copy on one device and paste on another.",
  },
];

const notice = "rounded-xl border p-4 text-sm";

export default async function AccountPage({
  searchParams,
}: {
  searchParams: Promise<{ purchase?: string; session_id?: string; signin?: string }>;
}) {
  const user = await getSessionUser();
  const query = await searchParams;

  if (user && query.session_id) {
    await fulfillCheckoutSession(query.session_id, user.uid);
  }

  let account = user ? await getAccountProfile(user.uid) : null;
  // Rare, explicit recovery for "paid but still unlicensed" (see entitlements).
  if (account && !account.purchased) {
    account = await recoverPurchaseFromStripe(account);
  }
  const purchaseJustMade = query.purchase === "success";
  const name = account?.displayName || "there";
  const initial = (account?.displayName || user?.email || "?").charAt(0).toUpperCase();

  return (
    <div className="relative z-10 flex min-h-screen flex-col">
      <Navbar />

      <main className="relative z-10 flex-grow px-4 pb-16 pt-28 sm:px-6 lg:pt-36">
        <div className="mx-auto max-w-4xl space-y-6">
          {/* Sent here by the checkout endpoint because there was no session */}
          {!user && query.signin === "required" && (
            <div role="status" className={`${notice} border-amber-500/30 bg-amber-500/10 text-amber-900 dark:text-amber-200`}>
              Please sign in first. Your purchase is linked to your Google account.
            </div>
          )}

          {/* Only for a signed-in user whose purchase is confirmed */}
          {purchaseJustMade && user && account?.purchased && (
            <div role="status" className={`${notice} flex items-start gap-3 border-emerald-500/30 bg-emerald-500/10 text-emerald-900 dark:text-emerald-200`}>
              <CheckCircle2 className="mt-0.5 h-5 w-5 shrink-0" aria-hidden="true" />
              <div>
                <p className="font-medium">Payment received</p>
                <p className="mt-0.5">Your license is active and the downloads are unlocked below.</p>
              </div>
            </div>
          )}

          {purchaseJustMade && user && account && !account.purchased && (
            <div role="status" className={`${notice} border-slate-300 bg-slate-100 text-slate-700 dark:border-slate-700 dark:bg-slate-800/60 dark:text-slate-300`}>
              We are still confirming your payment. Reload this page in a minute or two; your downloads unlock as soon as it is confirmed.
            </div>
          )}

          {/* Signed out */}
          {!user && (
            <section className="card mx-auto max-w-xl p-8 text-center sm:p-12" aria-labelledby="signin-title">
              <div className="icon-tile mx-auto mb-5 h-12 w-12">
                <Lock className="h-6 w-6" />
              </div>
              <h1 id="signin-title" className="text-3xl font-medium tracking-tight text-slate-950 dark:text-white">
                Sign in
              </h1>
              <p className="mx-auto mt-3 max-w-md text-base text-slate-600 dark:text-slate-400">
                Sign in with Google to see your downloads and setup on any device. Your license is tied to your Google account.
              </p>
              <div className="mt-7 flex flex-col items-center justify-center gap-3 sm:flex-row">
                <SignInButton className="btn btn-primary btn-lg w-full sm:w-auto">Sign in with Google</SignInButton>
                <Link href="/" className="btn btn-ghost btn-lg w-full sm:w-auto">
                  Back to home
                </Link>
              </div>
            </section>
          )}

          {/* Signed in */}
          {user && account && (
            <>
              <section className="card flex flex-col gap-4 p-6 sm:flex-row sm:items-center sm:justify-between" aria-labelledby="account-title">
                <div className="flex items-center gap-4">
                  <div className="flex h-12 w-12 shrink-0 items-center justify-center rounded-xl bg-blue-600 text-lg font-medium text-white" aria-hidden="true">
                    {initial}
                  </div>
                  <div className="min-w-0">
                    <h1 id="account-title" className="truncate text-2xl font-medium tracking-tight text-slate-950 dark:text-white">
                      Welcome, {name}
                    </h1>
                    <p className="truncate text-sm text-slate-500 dark:text-slate-400">{account.email || user.email}</p>
                  </div>
                </div>

                <div className="flex items-center gap-3 sm:flex-col sm:items-end sm:gap-1">
                  {account.purchased ? (
                    <span className="inline-flex items-center gap-1.5 text-sm font-medium text-emerald-700 dark:text-emerald-400">
                      <ShieldCheck className="h-4 w-4" aria-hidden="true" />
                      Lifetime license
                    </span>
                  ) : (
                    <span className="inline-flex items-center rounded-full bg-amber-500/10 px-3 py-1 text-sm font-medium text-amber-800 dark:text-amber-300">
                      No license yet
                    </span>
                  )}
                  {account.purchased && account.latestOrderId && (
                    <span className="font-mono text-xs text-slate-500 dark:text-slate-400">
                      Order {account.latestOrderId.slice(-8)}
                    </span>
                  )}
                </div>
              </section>

              {!account.purchased && (
                <section className="card p-6 sm:p-8" aria-labelledby="buy-title">
                  <h2 id="buy-title" className="text-2xl font-medium tracking-tight text-slate-950 dark:text-white">
                    Get lifetime access for $3
                  </h2>
                  <p className="mt-2 max-w-xl text-base text-slate-600 dark:text-slate-400">
                    One payment, no subscription.
                  </p>
                  <ul className="mt-5 grid gap-2.5 text-sm text-slate-700 sm:grid-cols-2 dark:text-slate-300">
                    {[
                      "Windows, macOS, Linux, Android and iOS apps",
                      "Text and image sync across your devices",
                      "AES-256-GCM encryption with your own key",
                      "All future updates",
                    ].map((item) => (
                      <li key={item} className="flex items-center gap-2">
                        <Check className="h-4 w-4 shrink-0 text-blue-600 dark:text-blue-400" aria-hidden="true" />
                        {item}
                      </li>
                    ))}
                  </ul>
                  <form method="POST" action="/api/checkout_sessions" className="mt-7">
                    <button type="submit" className="btn btn-primary btn-lg w-full sm:w-auto">
                      Continue to checkout
                    </button>
                  </form>
                </section>
              )}

              <section className="card p-6 sm:p-8" aria-labelledby="downloads-title">
                <div className="flex flex-col gap-3 sm:flex-row sm:items-end sm:justify-between">
                  <div>
                    <h2 id="downloads-title" className="text-2xl font-medium tracking-tight text-slate-950 dark:text-white">
                      Downloads
                    </h2>
                    <p className="mt-1 text-sm text-slate-600 dark:text-slate-400">
                      {account.purchased
                        ? "One card per platform. The app is named ClipSync on your device."
                        : "Direct installers unlock as soon as your purchase is complete."}
                    </p>
                  </div>
                </div>

                <ul className="mt-6 grid gap-4 sm:grid-cols-2">
                  {platforms.map(({ id, label, subtitle, Icon, store, direct, qr, note }) => (
                    <li
                      key={id}
                      className={`card-inner flex flex-col gap-4 p-5 ${
                        id === "ios" ? "sm:col-span-2" : ""
                      } ${!account.purchased && !store ? "opacity-75" : ""}`}
                    >
                      <div className="flex items-start justify-between gap-3">
                        <div className="flex items-center gap-3">
                          <div className="icon-tile">
                            <Icon className="h-5 w-5" aria-hidden="true" />
                          </div>
                          <div>
                            <h3 className="text-base font-medium text-slate-950 dark:text-white">{label}</h3>
                            <p className="text-xs text-slate-500 dark:text-slate-400">{subtitle}</p>
                          </div>
                        </div>
                        {account.purchased && qr && <QrModalButton platform={qr} />}
                      </div>

                      {note && <p className="text-xs leading-relaxed text-slate-600 dark:text-slate-400">{note}</p>}

                      <div className="mt-auto flex flex-wrap items-center gap-2 pt-1">
                        {store && (
                          <a
                            href={store.url}
                            target="_blank"
                            rel="noopener noreferrer"
                            className="btn btn-primary h-9 px-4 text-xs"
                          >
                            {store.StoreIcon === "microsoft" ? <MicrosoftIcon /> : <PlayIcon />}
                            <span>{store.label}</span>
                            <ExternalLink className="h-3.5 w-3.5" aria-hidden="true" />
                          </a>
                        )}

                        {account.purchased ? (
                          direct.map(({ os, label: btnLabel }) => (
                            <a
                              key={os}
                              href={`/api/download?os=${os}`}
                              className={`btn h-9 px-4 text-xs ${store ? "btn-secondary" : "btn-primary"}`}
                            >
                              <Download className="h-3.5 w-3.5" aria-hidden="true" />
                              <span>{btnLabel}</span>
                            </a>
                          ))
                        ) : (
                          <span className="inline-flex items-center gap-1.5 px-2 py-1 text-xs text-slate-500 dark:text-slate-400">
                            <Lock className="h-3.5 w-3.5" aria-hidden="true" />
                            {store ? "Direct installer locked" : "Locked"}
                          </span>
                        )}
                      </div>
                    </li>
                  ))}
                </ul>
              </section>

              {account.purchased && (
                <section className="card p-6 sm:p-8" aria-labelledby="setup-title">
                  <h2 id="setup-title" className="text-2xl font-medium tracking-tight text-slate-950 dark:text-white">
                    How to link your devices
                  </h2>
                  <ol className="mt-6 grid gap-4 sm:grid-cols-3">
                    {steps.map(({ title, body }, i) => (
                      <li key={title} className="card-inner p-4">
                        <span className="flex h-6 w-6 items-center justify-center rounded-full bg-blue-600 text-xs font-medium text-white">
                          {i + 1}
                        </span>
                        <h3 className="mt-3 text-sm font-medium text-slate-950 dark:text-white">{title}</h3>
                        <p className="mt-1 text-sm text-slate-600 dark:text-slate-400">{body}</p>
                      </li>
                    ))}
                  </ol>

                  <div className="mt-6">
                    <ServerUrl />
                  </div>
                </section>
              )}

              <section id="delete-account" className="card p-6 sm:p-8" aria-labelledby="delete-title">
                <h2 id="delete-title" className="text-lg font-medium text-slate-950 dark:text-white">
                  Delete account
                </h2>
                <p className="mt-1 mb-4 max-w-xl text-sm text-slate-600 dark:text-slate-400">
                  Removes your profile, purchase records and sign-in sessions on the website and in the apps. Order
                  records required for accounting may be kept as the law requires. See the{" "}
                  <a href="/clipsync-privacy.html" className="underline">privacy policy</a>.
                </p>
                <DeleteAccountButton />
              </section>
            </>
          )}
        </div>
      </main>

      <Footer />
    </div>
  );
}
