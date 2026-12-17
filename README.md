Agent-generated stuff in IGNOREME.md

Run this with:
python3 quotidian.py

## Possible Next Tasks

- [PUB] Make this accessible from quotidian.dreev.es even if it needs something running on my laptop to keep it up to date.
- [LNK] Favicon and link preview.
- [BEE] An expand/collapse triangle to the left of each progress bar. When expanded, show a simplified and stylized Beeminder-style graph of usage over time where the bright red line indicates perfectly paced linear usage that hits the limit exactly at the reset time.
- [RES] Seeing how many free resets I have is important. Can the rank order depend on this? If I have a free reset about to expire for provider foo then I want to hurry and hit 100% on foo and then use that reset in time to still hit 100% again before foo's time-based reset happens.
- [EXT] Need to see extra usage as well.
- [FIV] Add the five-hour usage quotas as needed but mostly i don't care about them. maybe some subtle very down-popped way to be aware if i'm about to have to wait for some number of hours for something?
- [TOO] Proper tooltips that work on mobile instead of title text
- [GRY] Why are all the refresh buttons graying out when one of them is pressed? Can this be fixed by making the code more elegant and having fewer if-statements? Relatedly, let's try just killing the refresh-all button altogether, with the corresponding simplifications to the code.
- [ACC] Show quotas for additional Claude account.
- [PER] Are we only able to get integer precentages for Codex usage?
- [EXP] Don't let logins expire or make it seamless to renew them.
- [TOK] Show actual tokens the best we can. Replace the dumb relative multipliers we currently have in in the Settings section at the bottom.


[I think the stuff below is sorted now]

How to show Fable vs non-Fable usage:
[scratch notes so far]
sanity check: let x be the amount of non-fable usage remaining between now and the orange bracket. let y be the amount of fable usage remaining till fable is maxed out. then x should equal... 2y? ugh, there's a way to make this intuitive and this sure is not it! rethinking:

let n be the exclusively non-fable usage.
let a be the fable usage.
the claude interface shows me things i don't actually care about: total usage, and fraction of that usage that's fable.
what i care about is a bar for n that goes from 0 to 100% and a bar for a that goes from 0 to 100%.

so the anthropic api gives us these: [wait, is this true? maybe not]
t = n+a [total usage as a fraction of total available usage]
f = a/(n+a) [the fraction of usage that's fable]

from those we can infer the numbers we want:
a = t f
n = t(1-f)

is that correct?
or, wait, does that defeat the point? i want to know when to switch from non-fable to fable so i don't hit the end of my total usage having spent less than half of it on fable. ie, i always want to max out my fable usage.