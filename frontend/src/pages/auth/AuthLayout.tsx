import * as React from 'react';
import { Gauge, LockKeyhole, Waypoints } from 'lucide-react';
import { Logo } from '@/components/brand/logo';

const features = [
  { Icon: Waypoints, title: 'Every run, one tree', body: 'Follow agents, chains, tools and LLM calls from the root span down.' },
  { Icon: Gauge, title: 'Numbers you can defend', body: 'Latency percentiles, token usage, and cost estimates with clear caveats.' },
  { Icon: LockKeyhole, title: 'Runs on your metal', body: 'Self-hosted, project-isolated, and reachable through SDKs or OTLP.' },
];

export function AuthLayout({
  title,
  description,
  children,
  footer,
  wide = false,
}: {
  title: string;
  description: React.ReactNode;
  children: React.ReactNode;
  footer?: React.ReactNode;
  wide?: boolean;
}) {
  return (
    <div className="relative min-h-screen overflow-hidden">
      <div aria-hidden="true" className="pointer-events-none absolute inset-0 grid-backdrop opacity-60" />
      <div
        aria-hidden="true"
        className="pointer-events-none absolute -top-40 right-[-10%] h-[520px] w-[520px] rounded-full bg-accent/10 blur-[120px]"
      />
      <div className="relative mx-auto flex min-h-screen w-full max-w-6xl flex-col px-5 py-6 sm:px-8 lg:px-10">
        <header className="flex items-center justify-between">
          <Logo markSize={30} showVersion />
          <span className="hidden items-center gap-2 rounded-full border border-line bg-surface/70 px-3 py-1 text-2xs font-medium text-muted backdrop-blur sm:inline-flex">
            <span className="h-1.5 w-1.5 rounded-full bg-accent" aria-hidden="true" />
            Self-hosted observability
          </span>
        </header>

        <main className="grid flex-1 items-center gap-12 py-10 lg:grid-cols-[minmax(0,1fr)_minmax(0,460px)] lg:gap-16">
          <section className="hidden lg:block" aria-label="About OpenSmith">
            <div className="max-w-lg">
              <p className="eyebrow mb-4">OpenSmith console</p>
              <h2 className="text-[2.6rem] font-semibold leading-[1.08] tracking-[-0.035em] text-ink">
                See every model call.
                <br />
                <span className="text-accent">Understand every token.</span>
              </h2>
              <p className="mt-5 max-w-md text-[0.95rem] leading-relaxed text-muted">
                A calm, dense observability console for teams running LLM agents in production. Trace what happened, inspect
                what was sent, and know what it cost — without shipping your data to someone else&apos;s cloud.
              </p>
              <ul className="mt-9 space-y-4">
                {features.map(({ Icon, title: featureTitle, body }) => (
                  <li key={featureTitle} className="flex gap-3.5">
                    <span className="mt-0.5 inline-flex h-8 w-8 shrink-0 items-center justify-center rounded-lg border border-line bg-surface-2 text-accent">
                      <Icon aria-hidden="true" className="h-4 w-4" />
                    </span>
                    <div>
                      <p className="text-sm font-medium text-ink">{featureTitle}</p>
                      <p className="mt-0.5 text-xs leading-relaxed text-muted">{body}</p>
                    </div>
                  </li>
                ))}
              </ul>
            </div>
          </section>

          <section className={wide ? 'mx-auto w-full max-w-xl' : 'mx-auto w-full max-w-[460px]'} aria-labelledby="auth-title">
            <div className="panel relative overflow-hidden p-6 shadow-lift sm:p-8">
              <div aria-hidden="true" className="absolute inset-x-0 top-0 h-px bg-gradient-to-r from-transparent via-accent/60 to-transparent" />
              <div className="mb-6 flex items-center gap-2.5 lg:hidden">
                <Logo markSize={26} />
              </div>
              <h1 id="auth-title" className="text-xl font-semibold tracking-[-0.025em] text-ink sm:text-2xl">
                {title}
              </h1>
              <div className="mt-1.5 text-sm leading-relaxed text-muted">{description}</div>
              <div className="mt-6">{children}</div>
            </div>
            {footer && <div className="mt-4 px-1 text-center text-xs leading-relaxed text-faint">{footer}</div>}
          </section>
        </main>

        <footer className="flex flex-col items-center justify-between gap-2 border-t border-line/70 pt-5 text-2xs text-faint sm:flex-row">
          <span>OpenSmith v0.1 · Open-source LLM observability</span>
          <span className="font-mono">OTLP/HTTP · SDK ingestion · data format v1</span>
        </footer>
      </div>
    </div>
  );
}
