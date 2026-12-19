Agent-generated stuff in IGNOREME.md

Run this with:
python3 quotidian.py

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

- [ALA] Feature request: Click on any countdown to set an alarm. It makes a little bell icon appear and when the countdown hits zero the page gets your attention with the name of the service the alarm was for. Zero words involved in the UI.
- [TOO] More tooltips, eg, for the now-tick.
- [EXT] On the graphs, extrapolate the current trend with a dotted line to see how when you'd hit 100% if you kept eating tokens at the current rate. Maybe buried in advanced settings is field for how much history (the last hour, by default?) to use for that extrapolation, or maybe there's a way to be smart/adaptive to get it to do what makes sense from eyeballing the graph?
- [DRG] Allow dragging the entries to reorder them? Probably we only want this if we can also click a header to re-sort by urgency, by name, by countdown, etc.
- [GEN] Don't hardcode things like "METU" -- use what the API says and have settings to set short versions of the names. We want this to all work for other people.
- [PUB] Make this accessible from quotidian.dreev.es even if it needs something running on my laptop to keep it up to date.
- [WHO] What's a reasonable way to let other people use quotidian.dreev.es like if there's some public place each person's quotidian.py script can send their data and then alice can go to quotidian.dreev.es/alice or something to see it. We probably aren't worried about passwords or anything. Nothing too sensitive about one's token usage.


## Tentatively Done

- [LOG] Throw away all the clutter about how long until the login will expire. If the login does expire just gray out the whole entry and put the command to log in again on top of it, perhaps with a click-to-copy.
- [BEE] An expand/collapse triangle to the left of each progress bar. When expanded, show a simplified and stylized Beeminder-style graph of usage over time where the bright red line indicates perfectly paced linear usage that hits the limit exactly at the reset time.
- [FIV] Add the five-hour usage quotas as needed. Maybe some subtle very down-popped way to be aware if I'm about to have to wait for some number of hours? Maybe like gray out the whole progress bar and show a countdown till the 5-hour limit is over?
- [TOO] Proper tooltips that work on mobile instead of title text
- [GRY] Why are all the refresh buttons graying out when one of them is pressed? Can this be fixed by making the code more elegant and having fewer if-statements? Relatedly, let's try just killing the refresh-all button altogether, with the corresponding simplifications to the code.
- [EXP] Don't let logins expire or make it seamless to renew them.
- [TOK] Show actual tokens the best we can. Replace the dumb relative multipliers we currently have in in the Settings section at the bottom.
- [RES] Seeing how many free resets I have is important. Can the rank order depend on this? If I have a free reset about to expire for provider foo then I want to hurry and hit 100% on foo and then use that reset in time to still hit 100% again before foo's time-based reset happens.
- [EXT] Need to see extra usage as well.
