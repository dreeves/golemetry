Agent-generated stuff in IGNOREME.md

Golemetry is a dashboard for all your AI usage to help you not waste your quotas.
It shows Beeminder-style graphs so you can pace your usage.

## How To Run Golemetry

Run this:
`
python3 golemetry.py
`
which also opens the dashboard in a browser.

## Defining the urgency function

Let:
- $q = 1 - (\text{used} + \text{unusable}) / 100$ be the fraction of usable quota remaining,
- $D$ be the full window duration in days,
- $t = T - \tau$ be the time in days remaining until the reset at time $T$ at current wall-clock time $\tau$.

Then the required pace as a function of time is:

$$
p(\tau) = \frac{q D}{T - \tau}
$$

We then define urgency as the rate at which the required pace would be rising right now if we weren't using any tokens:

$$
u = \frac{dp}{d\tau} = \frac{p}{t} = \frac{q D}{t^2}
$$

Add a bunch of boundary conditions and Bob is your uncle.

In particular, maybe you have free resets expiring at future times $T_0 < T_1 < \dots$ before $T$.

$$
u = \max\left(\frac{q D}{(T - \tau)^2},\; \max_{T_i < T} \frac{(q + i) D}{(T_i - \tau)^2}\right)
$$

Also sometimes there are 5-hour usage limits inside the weekly limit. Etc.

Basically we try to put them all in whatever order minimizes your chances of letting tokens go to waste if you always use the model at the top of the dashboard.


## How to visualize Claude usage with separate Fable quota

This was confusing.
There's a quota for total Claude usage and up to half of that can be Fable.
We assume that Fable is better and we want to max it out.
So we have separate progress bars for Fable and non-Fable Claude, plus an indicator of how much non-Fable usage you can use up before you'll start eating into your Fable usage.

[my scratch notes about this to clean up]
let x be the amount of non-fable usage remaining between now and the orange bracket. 
let y be the amount of fable usage remaining till fable is maxed out. 
then x should equal... 2y? ugh, there's a way to make this intuitive and this sure is not it! 
rethinking:

let n be the exclusively non-fable usage.
let a be the fable usage.
the claude interface shows me things i don't actually care about: total usage, and fraction of that usage that's fable.
what i care about is a bar for n that goes from 0 to 100% and a bar for a that goes from 0 to 100%.

imagine that we were given these two values:  
  * t = n+a = total usage as a fraction of total available usage
  * f = a/(n+a) = the fraction of usage that's fable

from those we can infer the numbers we want:
  * a = t f
  * n = t(1-f)

is that correct?
or, wait, does that defeat the point? 
i want to know when to switch from non-fable to fable so i don't hit the end of my total usage having spent less than half of it on fable. 
ie, i always want to max out my fable usage.
[end of scratch notes]


## Possible Next Tasks

- [FAB] I think the current version with the orange bracket is making sense, but I'd like to have the checkbox back after all, to say whether I care about separating fable and non-fable usage at all.

- [WAS] For the total-wasted graph, percentage is the wrong unit. Simplest may be "weeks", as in weeks of quota. Ideally it might be tokens, or dollars. For dollars maybe we need to know how much we're paying for each plan. But maybe dollars doesn't work if we're paying for a personal plan and an org plan and they're giving us the same thing but one is much cheaper. We haven't actually wasted more or less depending on which of the plans we max out and while leave partially unused.
- [ORA] Thinking out loud for now: what if you could drag the orange bracket along the progress bar. If you drag it as far left as it will go then the full progress bar tells you how much non-Fable usage you can use if you don't use Fable. If you drag it as far right as it will go then... wait, did I mix up left/right here? It's hella confusing in words and I don't know if it would be intuitive if implemented. If done right, we could perhaps drop the "is Fable preferrable" checkbox. Or maybe simpler: just always have the non-Fable progress bar include the full fable+non-fable quota, with the orange bracket at the appropriate place. Then it's just up to you: if you care about maximizing fable, don't let the non-fable progress bar go past the orange bracket. That's nice and simple so that's where we should start. The only reason for the dragging would be if we wanted to effectively zoom in to the region up to orange bracket. I think that's what the status quo does -- or technically the max of the orange bracket and the amount of non-fable usage so far.
- [FIV] I think there's a better way to do the five-hour timers. What about a mini progress bar nestled in the upper right of each entry, where the current 5-hour countdowns are?

- [PUB] Make this accessible from golemetry.dreev.es even if it needs something running on my laptop to keep it up to date.
- [WHO] What's a reasonable way to let other people use golemetry.dreev.es like if there's some public place each person's golemetry.py script can send their data and then alice can go to golemetry.dreev.es/alice or something to see it. We probably aren't worried about passwords or anything. Nothing too sensitive about one's token usage.


## Tentatively Done

- [HOL] Currently getting 2x usage for the holidays. Does that change anything for Golemetry?


## Alternative Name Ideas

* `quotidian`