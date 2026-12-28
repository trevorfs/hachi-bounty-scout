# Hack-mas submission pack — Hachi Bounty Scout

Deadline: before midnight PST Fri Jan 1, 2027 = **Sat Jan 2, 2027 14:59 WIB**.
Official rules: https://fly.io/hackmas/

## Required by the rules

- [ ] Agent runs on a Fly Sprite (needs lopan's Fly.io account — not created by the agent)
- [ ] Uses at least one Sprites connector (GitHub connector connected + access policy grants the Sprite)
- [ ] Public code link (push this folder to a public GitHub repo under lopan's account)
- [ ] Demo posted on X / Bluesky / LinkedIn / Reddit tagging @flydotio (video earns informal bonus points)
- [ ] Submit form: code link + demo link + short description

## Short description (paste-ready)

Hachi Bounty Scout is a personal agent that lives on a Fly Sprite and hunts GitHub bounty and security opportunities for me. It discovers the GitHub Sprites connector with sprite-env, searches through the gateway with no token on the Sprite, ranks leads by reward, labels, deadline, crowding and freshness, refreshes itself every two minutes, pushes live updates to its React page over server-sent events, and keeps a persistent SQLite digest on the Sprite disk.

## 60-second demo script

1. Show `sprite-env connectors find github` → `"match": "connected"` (no token shown).
2. Open the Sprite URL. No button to press: the agent refreshes GitHub in the background and the page updates live (show the Live pill and next-check countdown).
3. Show ranked cards with scores and reasons; open one real issue.
4. Show `/api/digest` plain-text digest.
5. Restart/reopen the Sprite URL and show the digest persisted.
6. Say the line: "The GitHub key stays outside the snow globe — my agent never holds it."

## X post draft (post only after real Sprite demo exists)

Built Hachi Bounty Scout for @flydotio Hack-mas 🎄
A personal agent living on a Sprite that hunts GitHub bounty/security opportunities through a Sprites connector — no GitHub token ever enters the Sprite.
Ranked digest, persistent memory, explainable scores.
Code: <repo link>
Demo: <video/link>

## Blockers that need lopan

1. Fly.io account (create it himself; free plan covers hackathon compute, but check card/credit terms before adding any card — do not pay).
2. GitHub connector OAuth approval in the Fly dashboard + access policy grant for the Sprite.
3. Public GitHub repo push + X demo post from lopan's accounts.
4. Model subscription is NOT required for this agent runtime (deterministic scoring). It is only needed if he wants to use a preinstalled coding agent inside the Sprite.
