"""Limits on what a figure can be before it is taken for a filing's mistake."""

#: No US-listed company earns this much a share: Berkshire's class A, the
#: highest, has yet to reach it in a full year. What does is a share count or an
#: income filed under the EPS tag (ICE's March 2015 quarter, 112,000,000), or a
#: loss per share multiplied by a run of reverse splits. It is served as absent.
MAX_EPS = 100_000
