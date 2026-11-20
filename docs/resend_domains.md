# Free domains for Resend

`ResendChannel` sends email through Resend. This page lists ways to get a sending domain for free. Checked on 2026-11-20.

## Do you need one?

Not for alerts to yourself. With `RESEND_FROM=onboarding@resend.dev`, Resend sends to your Resend account's email. Any other recipient gets a 403 until you verify a domain.

## What Resend needs

Resend checks three DNS records on your domain:

| Name | Type | What it is |
|---|---|---|
| `send` | MX | Bounce handling |
| `send` | TXT | SPF |
| `resend._domainkey` | TXT | DKIM |

A free domain works only if you can add these records.

## Options

| Option | Cost | Resend records | How you set it up | Catch |
|---|---|---|---|---|
| `onboarding@resend.dev` | Free | Not needed | Nothing to set up | Sends only to your own Resend email. |
| is-a.dev | Free | Yes, directly. MX and TXT are supported, and nested names like `send.yourname.is-a.dev` are allowed. | One PR to their GitHub repo with `yourname.json`, `send.yourname.json` and `resend._domainkey.yourname.json`. | Volunteers review it, so wait times vary. The root name must relate to software development. |
| DigitalPlat (`.us.kg`, `.dpdns.org`, `.qzz.io`, `.xx.kg`, `.qd.je`) | Free | Yes, in your own DNS host, such as Cloudflare's free plan. | Register the domain, then point it at your DNS host's nameservers. | One domain per account. Renewal and ID-check rules not found. One user reported some of its nameservers down. |
| eu.org | Free | Only if you run your own DNS. eu.org only delegates the name. | Set up your nameservers first, then apply. | Manual approval. They say "a few days". Users report months. Names directly under eu.org are discouraged. |
| GitHub Student Pack | Free for 1 year | Yes. It is a normal domain. | A `.me` domain from Namecheap. | Students only. You pay to renew after a year. |
| A cheap paid domain | A few dollars a year | Yes | Any registrar | Not free, but the most reliable. |

## Notes

- is-a.dev is the easiest free option. It needs no nameservers.
- Not checked for is-a.dev: its Terms page did not load, so its email rules are unknown. No report was found of Resend verifying an is-a.dev name. Vercel once wrongly treated is-a.dev names as already claimed.
- Mail from free domains may land in spam more often. Telegram is the more reliable alert.

## Sources

- [Resend: 403 with resend.dev](https://resend.com/docs/knowledge-base/403-error-resend-dev-domain)
- [Resend: add a domain](https://www.resend.com/docs/add-a-domain)
- [is-a.dev FAQ](https://docs.is-a.dev/faq/)
- [is-a.dev domain structure](https://docs.is-a.dev/domain-structure/)
- [is-a.dev register repo](https://github.com/is-a-dev/register)
- [Vercel community: is-a.dev verification issue](https://community.vercel.com/t/unable-to-verify-is-a-dev-domain-linked-to-another-vercel-account/45349)
- [DigitalPlat FreeDomain](https://github.com/DigitalPlatDev/FreeDomain)
- [InfinityFree forum: DigitalPlat DNS error](https://forum.infinityfree.com/t/dns-error-on-my-domain/115464)
- [EU.org policy](https://nic.eu.org/policy.html)
- [EU.org register steps](https://nic.eu.org/register.html)
- [InfinityFree forum: eu.org approval time](https://forum.infinityfree.com/t/time-taken-to-get-eu-org-domain-approval/92362)
- [GitHub Student Developer Pack](https://education.github.com/pack)
