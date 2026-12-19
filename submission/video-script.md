# Video script (about 3 minutes)

Live site: https://businessedge-web.vercel.app

## 1. Intro (0:00 to 0:30)

**On screen:** your face, or the landing page at businessedge-web.vercel.app.

"Hi, I'm [Your name]. This is BusinessEdge AI. You give it a company, it researches that company and its competitors on the web with Tavily and Firecrawl, and it remembers what it found using Hindsight. Today I'll show why that memory matters, and why I made sure every memory says where it came from."

## 2. The problem (0:30 to 1:00)

**On screen:** the AI Research page, with an empty company.

"Without memory, every research run starts cold. Research Stripe today, then again next month, and the agent has no idea what it saw before. The opposite problem is worse: give an agent naive memory and it starts remembering a random blog's pricing claim as if it were fact. I wanted memory that compounds, but stays honest."

## 3. Live demo (1:00 to 2:30)

**On screen:** log in, open AI Research, type `stripe.com`, set the industry to Payments, select "Products & Services" and "Pricing", then click Start Research.

"First, the run recalls what Hindsight already knows about Stripe. Then it searches and extracts fresh sources in parallel."

**On screen:** the progress card, from Queued through Running to Completed, ending with "11 evidence items saved with sources."

"Every finding is saved as evidence with its source, and the run's evidence is retained into this company's own Hindsight bank: one bank per company."

**On screen:** View intelligence, then the Evidence tab. Scroll through the claims, their confidence and the source links.

**On screen:** the Memory tab. Type "Stripe pricing" and search.

"This is recall from Hindsight. Look at the labels. 'Unverified research' means a website claimed this. Here, a blog says Stripe Billing starts at $620 a month, and it's marked as that blog's claim. Hindsight also writes its own consolidated observations, and those are labelled 'Hindsight synthesis'."

**On screen (optional):** `backend/app/memory/records.py`, highlighting `provenance_for`.

"That's this function: observations from Hindsight become `memory_synthesis`, and everything else keeps the label it was written with."

**On screen:** click New Run on the same company.

"Here's the before and after. The next run on Stripe starts by recalling what the last run found, so it's no longer starting from zero."

## 4. Takeaway (2:30 to 3:00)

**On screen:** your face, or the dashboard.

"What surprised me: Hindsight doesn't just store what you give it. It consolidates it. My first live test failed because it returned memories I never wrote. The fix wasn't to filter them out. It was to label them. If you build agent memory, decide provenance when you write, and put one memory bank behind each customer. Thanks for watching."

## Video title options

1. I Gave My Research Agent Memory, and It Started Citing Its Sources
2. Agent Memory That Knows What's a Fact and What's a Claim
3. One Memory Bank Per Customer: Building Agent Memory With Hindsight
4. My AI Research Agent Remembers Every Company It's Studied
5. Why My Agent Labels Every Memory (Hindsight Demo)

## Thumbnail prompt (for Nano Banana)

Generate a viral thumbnail for this YouTube video. Make the thumbnail attention-grabbing and something people scrolling would want to click on. The aspect ratio needs to be 16:9. Show a glowing blue 3D cube with the letter "B" and floating cards labelled "Unverified research" and "Hindsight synthesis", with bold text: "MY AGENT KNOWS WHAT'S A FACT". [Attach your photo.]
