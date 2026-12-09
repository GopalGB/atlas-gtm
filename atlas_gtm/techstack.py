"""Technographics: detect a site's tech stack from HTML + response headers (no LLM, no paid API).

Signatures are substring/regex checks against the raw HTML, the `generator` meta tag and
response headers. Extend `SIGNATURES` to add tools that matter for your ICP.
"""

from __future__ import annotations

import re

# name -> (category, [patterns checked against lowercased html], [header substrings "header:value"])
SIGNATURES: dict[str, tuple[str, list[str], list[str]]] = {
    # Analytics / product analytics
    "Google Analytics": ("analytics", ["googletagmanager.com/gtag/js", "google-analytics.com/analytics.js", "gtag('config'"], []),
    "Google Tag Manager": ("tag-manager", ["googletagmanager.com/gtm.js"], []),
    "Segment": ("analytics", ["cdn.segment.com/analytics.js", "analytics.load("], []),
    "Mixpanel": ("analytics", ["cdn.mxpnl.com", "mixpanel.init("], []),
    "Amplitude": ("analytics", ["cdn.amplitude.com", "amplitude.getinstance", "@amplitude/"], []),
    "Heap": ("analytics", ["cdn.heapanalytics.com", "heap.load("], []),
    "PostHog": ("analytics", ["posthog.init(", "i.posthog.com", "app.posthog.com"], []),
    "Hotjar": ("analytics", ["static.hotjar.com", "hjsetting"], []),
    "Microsoft Clarity": ("analytics", ["clarity.ms/tag"], []),
    "FullStory": ("analytics", ["fullstory.com/s/fs.js", "_fs_org"], []),
    "Plausible": ("analytics", ["plausible.io/js"], []),
    # Marketing automation / CRM
    "HubSpot": ("marketing-automation", ["js.hs-scripts.com", "js.hsforms.net", "hs-analytics.net", "js.hs-banner.com"], []),
    "Marketo": ("marketing-automation", ["munchkin.marketo.net", "mktoforms"], []),
    "Pardot": ("marketing-automation", ["pi.pardot.com", "piaid"], []),
    "Salesforce": ("crm", ["webto.salesforce.com", "service.force.com/embeddedservice"], []),
    "Mailchimp": ("email-marketing", ["chimpstatic.com", "list-manage.com"], []),
    "Klaviyo": ("email-marketing", ["static.klaviyo.com", "klaviyo.com/onsite"], []),
    "ActiveCampaign": ("marketing-automation", ["trackcmp.net", "activehosted.com"], []),
    "Customer.io": ("marketing-automation", ["customerioforms", "track.customer.io", "assets.customer.io"], []),
    "Braze": ("marketing-automation", ["js.appboycdn.com", "braze.com/web-sdk"], []),
    # Sales intelligence / ABM (strong signal of a sales-led org)
    "6sense": ("abm", ["j.6sc.co"], []),
    "Demandbase": ("abm", ["tag.demandbase.com"], []),
    "Clearbit": ("abm", ["tag.clearbitscripts.com", "x.clearbitjs.com"], []),
    "ZoomInfo": ("abm", ["ws.zoominfo.com", "zisessionid"], []),
    "RB2B": ("abm", ["rb2b.com", "reb2b.js"], []),
    "Chili Piper": ("scheduling", ["js.chilipiper.com"], []),
    "Calendly": ("scheduling", ["assets.calendly.com", "calendly.com/"], []),
    # Chat / support
    "Intercom": ("chat", ["widget.intercom.io", "intercomsettings", "js.intercomcdn.com"], []),
    "Drift": ("chat", ["js.driftt.com", "drift.load("], []),
    "Zendesk": ("support", ["static.zdassets.com", "zendesk.com/embeddable"], []),
    "Crisp": ("chat", ["client.crisp.chat"], []),
    "Freshchat/Freshdesk": ("support", ["wchat.freshchat.com", "freshdesk.com", "freshworks.com"], []),
    "LiveChat": ("chat", ["cdn.livechatinc.com"], []),
    "Tidio": ("chat", ["code.tidio.co"], []),
    "Qualified": ("chat", ["js.qualified.com"], []),
    # CMS / site builders / e-commerce
    "WordPress": ("cms", ["wp-content/", "wp-includes/"], []),
    "Webflow": ("cms", ["webflow.js", "wf-page", "assets.website-files.com", "cdn.prod.website-files.com"], []),
    "Wix": ("cms", ["static.wixstatic.com", "wix-bolt"], ["x-wix-request-id:"]),
    "Squarespace": ("cms", ["static1.squarespace.com", "squarespace.com"], []),
    "Shopify": ("ecommerce", ["cdn.shopify.com", "shopify.theme"], ["x-shopify-stage:"]),
    "WooCommerce": ("ecommerce", ["wp-content/plugins/woocommerce"], []),
    "Magento": ("ecommerce", ["mage/cookies", "mage-init"], []),
    "BigCommerce": ("ecommerce", ["cdn11.bigcommerce.com"], []),
    "Ghost": ("cms", ["ghost-portal", "ghost-sdk"], []),
    "Framer": ("cms", ["framerusercontent.com", "framer.com/m/"], []),
    "Contentful": ("cms", ["ctfassets.net"], []),
    "Sanity": ("cms", ["cdn.sanity.io"], []),
    # Front-end frameworks
    "Next.js": ("framework", ["/_next/static", "__next_data__"], ["x-powered-by:next.js"]),
    "Nuxt": ("framework", ["/_nuxt/", "__nuxt"], []),
    "Gatsby": ("framework", ["___gatsby", "gatsby-"], []),
    "React": ("framework", ["data-reactroot", "react-dom"], []),
    "Vue.js": ("framework", ["data-v-", "vue.runtime", "__vue__"], []),
    "Angular": ("framework", ["ng-version", "ng-app"], []),
    "Svelte": ("framework", ["svelte-", "__sveltekit"], []),
    # Payments / billing
    "Stripe": ("payments", ["js.stripe.com"], []),
    "PayPal": ("payments", ["paypal.com/sdk/js", "paypalobjects.com"], []),
    "Razorpay": ("payments", ["checkout.razorpay.com"], []),
    "Paddle": ("payments", ["cdn.paddle.com"], []),
    "Chargebee": ("payments", ["js.chargebee.com"], []),
    # Hosting / CDN / infra
    "Cloudflare": ("cdn", ["cdnjs.cloudflare.com", "/cdn-cgi/"], ["server:cloudflare", "cf-ray:"]),
    "Vercel": ("hosting", [], ["server:vercel", "x-vercel-id:"]),
    "Netlify": ("hosting", [], ["server:netlify", "x-nf-request-id:"]),
    "Amazon CloudFront": ("cdn", [], ["x-amz-cf-id:", "via:cloudfront"]),
    "Fastly": ("cdn", [], ["x-served-by:cache-"]),
    "Akamai": ("cdn", ["akamaihd.net"], ["server:akamai"]),
    "nginx": ("server", [], ["server:nginx"]),
    "GitHub Pages": ("hosting", [], ["server:github.com", "x-github-request-id:"]),
    # Ads / pixels
    "Meta Pixel": ("ads", ["connect.facebook.net", "fbq('init'"], []),
    "LinkedIn Insight": ("ads", ["snap.licdn.com", "_linkedin_partner_id"], []),
    "Google Ads": ("ads", ["googleadservices.com", "googlesyndication.com"], []),
    "TikTok Pixel": ("ads", ["analytics.tiktok.com"], []),
    "Reddit Pixel": ("ads", ["redditstatic.com/ads"], []),
    # Experimentation / consent
    "Optimizely": ("experimentation", ["cdn.optimizely.com"], []),
    "VWO": ("experimentation", ["dev.visualwebsiteoptimizer.com"], []),
    "OneTrust": ("consent", ["cdn.cookielaw.org"], []),
    "Cookiebot": ("consent", ["consent.cookiebot.com"], []),
    # Auth / identity
    "Auth0": ("auth", ["cdn.auth0.com", ".auth0.com"], []),
    "Clerk": ("auth", ["clerk.accounts.dev", "clerk.browser"], []),
    "Okta": ("auth", ["oktacdn.com"], []),
    # Docs / dev-tools (signals a developer-facing product)
    "ReadMe": ("docs", ["readme.io", "readmeio"], []),
    "Mintlify": ("docs", ["mintlify.s3", "mintcdn.com"], []),
    "GitBook": ("docs", ["gitbook.io", "gitbook.com"], []),
    "Docusaurus": ("docs", ["docusaurus"], []),
    # Careers / ATS (hiring signal)
    "Greenhouse": ("ats", ["boards.greenhouse.io", "job-boards.greenhouse.io", "grnh.se"], []),
    "Lever": ("ats", ["jobs.lever.co"], []),
    "Ashby": ("ats", ["jobs.ashbyhq.com"], []),
    "Workable": ("ats", ["apply.workable.com"], []),
    "SmartRecruiters": ("ats", ["jobs.smartrecruiters.com"], []),
    "Workday": ("ats", ["myworkdayjobs.com"], []),
}

_AMBIGUOUS_SHORT = {"docusaurus"}


def detect(html: str, headers: dict[str, str] | None = None, generator: str = "") -> list[dict]:
    """Return detected technologies as [{name, category, evidence}]."""
    low = (html or "").lower()
    header_lines = [f"{k.lower()}:{v.lower()}" for k, v in (headers or {}).items()]
    gen = (generator or "").lower()
    found: list[dict] = []
    for name, (category, html_patterns, header_patterns) in SIGNATURES.items():
        evidence = None
        for p in html_patterns:
            if p in _AMBIGUOUS_SHORT:
                # require a word-ish boundary for short/generic tokens
                if re.search(r"(?<![a-z0-9])" + re.escape(p), low):
                    evidence = f"html:{p}"
                    break
            elif p in low:
                evidence = f"html:{p}"
                break
        if not evidence:
            for hp in header_patterns:
                if any(line.startswith(hp) or (hp in line) for line in header_lines):
                    evidence = f"header:{hp}"
                    break
        if not evidence and gen and name.lower().split(".")[0] in gen:
            evidence = f"generator:{generator}"
        if evidence:
            found.append({"name": name, "category": category, "evidence": evidence})
    return found
