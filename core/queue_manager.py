"""
One permanent queue per guild. A song never gets removed from the
queue just because it finished playing, this backend keeps every
track that's ever been queued around (until it gets trimmed, see
trim_to below) so skipping backward and shuffle can both reach songs
that already played. That's the whole point of this rewrite, the old
model popped a track off into history the moment it played, which
meant there was nothing left to shuffle back into once it was gone.

Two lists do the actual work:

- tracks: every song ever queued, in the order it was added. This is
  the pool shuffle draws from and the order sequential playback walks
  through. It only shrinks when a track gets manually removed, someone
  leaves voice and their queued songs get pulled out, or the length
  cap trims old already-played tracks off the front.
- played: what actually played, in the order it actually played. This
  is a plain log of fact, it's what backs skip-back. Going backward
  should always hand you back exactly what you already heard, not a
  fresh random pick, so it never gets regenerated, only walked.

`position` points into `played`, not `tracks`. -1 means nothing has
played yet this session. `current` is derived from that, there's no
separate field to keep in sync.
"""
import random
from dataclasses import dataclass, field
from typing import Optional

from sources.youtube import Track
from utils.logger import get_logger

logger = get_logger(__name__)

# how the persistent shuffle mode behaves. "bag" shuffles the whole
# pool once, hands songs out one at a time with no repeats until
# every song's had a turn, then reshuffles and starts a fresh lap,
# this is what basically every major music app actually does under
# the "shuffle" label even though people call it random. "random"
# draws independently every single time with no memory of what
# already played this lap. it's the more literal reading of the word
# "shuffle" but it's also the one that famously made early ipods feel
# like they kept replaying the same handful of songs, since true
# independence makes clustering just as likely as an even spread.
SHUFFLE_MODE_BAG = "bag"
SHUFFLE_MODE_RANDOM = "random"


@dataclass
class GuildQueue:
    tracks: list[Track] = field(default_factory=list)
    played: list[Track] = field(default_factory=list)
    position: int = -1

    loop_current: bool = False
    loop_queue: bool = False
    autoplay: bool = False

    # persistent shuffle mode, same family as the loop flags above.
    # off by default, matches every other toggle here and matches the
    # old one-shot /shuffle command not doing anything until someone
    # actually turns it on.
    shuffle: bool = False
    # which flavor applies while shuffle is on. resets to the default
    # alongside everything else in this dataclass on a bot restart,
    # this is session state like loop and autoplay, not a lasting
    # per-server preference the way /language is.
    shuffle_mode: str = SHUFFLE_MODE_BAG

    # how far sequential playback has walked through `tracks`. this
    # keeps getting remembered (but ignored) while shuffle is on, so
    # turning shuffle back off resumes from where sequential playback
    # actually left off instead of restarting from the top.
    _sequential_cursor: Optional[Track] = None

    # the shuffled draw pile for bag mode, consumed from the front and
    # refilled with a fresh shuffle of `tracks` once it runs dry.
    _shuffle_bag: list[Track] = field(default_factory=list)

    @property
    def current(self) -> Optional[Track]:
        if 0 <= self.position < len(self.played):
            return self.played[self.position]
        return None

    @property
    def upcoming(self) -> list[Track]:
        """
        Everything that would play next, in whatever order that
        actually means right now. /queue no longer reads this
        directly, it shows the whole session instead, but this still
        backs clearing the upcoming queue, prewarming the next track,
        and pulling a leaving user's still-unplayed songs.

        The three modes each answer "what's next" differently: bag
        mode has an actual committed draw order sitting right there
        in the bag, true random mode has no fixed order at all so this
        just shows the pool anything could be drawn from, and
        sequential mode is the straightforward tail of `tracks` after
        wherever the cursor's sitting.
        """
        if self.shuffle:
            if self.shuffle_mode == SHUFFLE_MODE_BAG:
                return list(self._shuffle_bag)
            return [t for t in self.tracks if t is not self.current]

        if self._sequential_cursor is None:
            return list(self.tracks)
        try:
            idx = self.tracks.index(self._sequential_cursor)
        except ValueError:
            # cursor track got trimmed or removed out from under us,
            # nothing left to anchor off of, treat everything as
            # up next rather than crashing
            return list(self.tracks)
        return self.tracks[idx + 1:]

    def add(self, track: Track):
        self.tracks.append(track)
        logger.debug(f"[queue] added '{track.title}', {len(self.tracks)} track(s) total")

    def add_many(self, tracks: list[Track]):
        self.tracks.extend(tracks)
        logger.debug(f"[queue] added {len(tracks)} track(s), {len(self.tracks)} total")
        # bag mode hands songs out one per lap with no repeats, if a
        # batch lands mid-lap the new tracks need a spot in the
        # current bag too, otherwise they'd just sit untouched until
        # the bag empties and reshuffles on its own, which could be a
        # long wait on an active queue
        if self.shuffle and self.shuffle_mode == SHUFFLE_MODE_BAG and self._shuffle_bag:
            for track in tracks:
                insert_at = random.randint(0, len(self._shuffle_bag))
                self._shuffle_bag.insert(insert_at, track)

    def clear_upcoming(self):
        """
        Drops everything not yet played, leaves current and history
        untouched. This is what /clearqueue does, it's meant to wipe
        out what's coming up next without interrupting the song
        that's actually playing right now.
        """
        to_remove = self.upcoming
        for track in to_remove:
            self._remove_track(track)
        logger.debug(f"[queue] cleared {len(to_remove)} upcoming track(s)")

    def reset(self):
        """
        Wipes this queue back to a completely blank slate, no tracks,
        no history, every toggle back to its default. Used for a full
        /stop or /disconnect, where the whole session is meant to
        start over, as opposed to clear_upcoming which only touches
        what hasn't played yet.
        """
        self.tracks.clear()
        self.played.clear()
        self.position = -1
        self._sequential_cursor = None
        self._shuffle_bag.clear()
        self.loop_current = False
        self.loop_queue = False
        self.autoplay = False
        self.shuffle = False
        self.shuffle_mode = SHUFFLE_MODE_BAG
        logger.debug("[queue] reset to a blank state")

    def _refill_bag(self, exclude: Optional[Track] = None):
        """
        Shuffles a fresh lap out of every track in the queue. exclude
        is the track that just finished, if it lands at the very
        front of the new bag it'd play again immediately, so this
        swaps it further back instead of leaving it out of the lap
        entirely. Every song still gets exactly one turn per lap,
        it's just not guaranteed to be first.
        """
        pool = list(self.tracks)
        random.shuffle(pool)
        if exclude is not None and len(pool) > 1 and pool[0] is exclude:
            swap_with = random.randint(1, len(pool) - 1)
            pool[0], pool[swap_with] = pool[swap_with], pool[0]
        self._shuffle_bag = pool
        logger.debug(f"[queue] shuffle bag refilled with {len(pool)} track(s)")

    def _draw_shuffled(self) -> Optional[Track]:
        if not self.tracks:
            return None
        if self.shuffle_mode == SHUFFLE_MODE_RANDOM:
            pool = [t for t in self.tracks if t is not self.current] or list(self.tracks)
            return random.choice(pool)
        # bag mode
        if not self._shuffle_bag:
            self._refill_bag(exclude=self.current)
        return self._shuffle_bag.pop(0) if self._shuffle_bag else None

    def _draw_sequential(self) -> Optional[Track]:
        if not self.tracks:
            return None

        if self._sequential_cursor is None:
            idx = -1
        else:
            try:
                idx = self.tracks.index(self._sequential_cursor)
            except ValueError:
                # cursor's track got removed out from under it, safest
                # fallback is the start of whatever's left rather than
                # raising over it
                idx = -1

        if idx + 1 < len(self.tracks):
            nxt = self.tracks[idx + 1]
        elif self.loop_queue:
            nxt = self.tracks[0]
        else:
            return None

        self._sequential_cursor = nxt
        return nxt

    def next(self, ignore_loop: bool = False) -> Optional[Track]:
        """
        Advances playback by one track. If we're stepping into
        territory `played` already covers (someone went back and then
        forward again), this just replays that recorded slot instead
        of drawing a fresh pick, that's what keeps forward and
        backward symmetrical instead of a forward step after going
        back rerolling a shuffle pick that already happened.
        """
        if self.loop_current and not ignore_loop and self.current is not None:
            logger.debug(f"[queue] track loop active, replaying '{self.current.title}'")
            return self.current

        if self.position + 1 < len(self.played):
            self.position += 1
            logger.debug(f"[queue] replaying recorded next: '{self.played[self.position].title}'")
            return self.played[self.position]

        nxt = self._draw_shuffled() if self.shuffle else self._draw_sequential()
        if nxt is None:
            logger.debug("[queue] nothing left to play")
            return None

        self.played.append(nxt)
        self.position = len(self.played) - 1
        logger.debug(f"[queue] advanced to '{nxt.title}', position {self.position}")
        return nxt

    def previous(self) -> Optional[Track]:
        if self.position <= 0:
            return None
        self.position -= 1
        track = self.played[self.position]
        logger.debug(f"[queue] stepped back to '{track.title}'")
        return track

    def skip_forward(self, count: int) -> Optional[Track]:
        """Advances by `count` tracks. Same loop_current handling as a plain next()."""
        track = None
        for _ in range(max(count, 1)):
            track = self.next()
            if track is None:
                break
        return track

    def skip_backward(self, count: int) -> Optional[Track]:
        track = None
        for _ in range(max(count, 1)):
            track = self.previous()
            if track is None:
                break
        return track

    def has_previous(self) -> bool:
        return self.position > 0

    def remove_at_absolute(self, index: int) -> Optional[Track]:
        """
        Removes a track by its position in the full insertion-ordered
        `tracks` list, which is what /queue actually shows now that it
        displays the whole session (history and upcoming both)
        instead of just what's left to play. Doesn't refuse to touch
        history on its own, removing an already-played track is safe,
        it's still sitting untouched in `played` afterward so skip-
        back still works, it just won't show up in the list anymore.

        Deliberately doesn't special-case "that's the currently
        playing track" here, the cog checks that before ever calling
        this, since it needs to send a specific message about it
        rather than the generic "nothing there" one.
        """
        if not (0 <= index < len(self.tracks)):
            logger.debug(f"[queue] remove_at_absolute({index}) out of range, {len(self.tracks)} track(s) total")
            return None
        track = self.tracks[index]
        self._remove_track(track)
        logger.debug(f"[queue] removed '{track.title}' at absolute index {index}")
        return track

    def remove_by_user(self, user_id: int) -> list[Track]:
        removed = [t for t in self.upcoming if t.requested_by == user_id]
        for track in removed:
            self._remove_track(track)
        if removed:
            logger.debug(f"[queue] removed {len(removed)} track(s) belonging to user {user_id}")
        return removed

    def _remove_track(self, track: Track):
        if track in self.tracks:
            self.tracks.remove(track)
        if track in self._shuffle_bag:
            self._shuffle_bag.remove(track)

    def trim_to(self, max_size: int):
        """
        Drops the oldest already-played tracks off the front of
        `tracks` once the total goes over max_size, that's the whole
        mechanism for keeping a permanent queue from growing forever
        under a long autoplay session.

        Only ever touches a track that's both already in `played` and
        sits strictly before the current position, and never the
        sequential cursor's track or the one currently playing. That's
        what keeps this safe to call at any time, nothing that's still
        needed for pointer math or for what plays next ever gets
        evicted. If there's nothing eligible to trim, this just leaves
        the queue over size, the cap only rejects new adds on its own,
        it doesn't force out something that's still needed.
        """
        if max_size <= 0:
            return

        while len(self.tracks) > max_size:
            candidate = self.tracks[0]

            if candidate is self._sequential_cursor or candidate is self.current:
                break
            if candidate not in self.played:
                break

            played_idx = self.played.index(candidate)
            if played_idx >= self.position:
                # hasn't actually played relative to where we are, not
                # safe to touch
                break

            self.tracks.pop(0)
            self.played.pop(played_idx)
            self.position -= 1
            logger.debug(f"[queue] trimmed '{candidate.title}' from history to respect max size {max_size}")

    def __len__(self):
        return len(self.upcoming)


class QueueManager:
    """Holds a GuildQueue per guild id, created lazily."""

    def __init__(self):
        self._queues: dict[int, GuildQueue] = {}

    def get(self, guild_id: int) -> GuildQueue:
        if guild_id not in self._queues:
            logger.debug(f"[queue_manager] creating new GuildQueue for guild {guild_id}")
            self._queues[guild_id] = GuildQueue()
        return self._queues[guild_id]

    def reset(self, guild_id: int):
        """
        Mutates the existing GuildQueue in place rather than replacing
        it in the dict. GuildPlayer holds a direct reference to the
        GuildQueue object it was built with, so swapping in a brand
        new one here would leave the player pointed at a stale,
        orphaned queue that nothing ever touches again.
        """
        if guild_id in self._queues:
            logger.debug(f"[queue_manager] resetting existing GuildQueue for guild {guild_id} in place")
            self._queues[guild_id].reset()
        else:
            logger.debug(f"[queue_manager] reset called for guild {guild_id} with no existing queue, creating one")
            self._queues[guild_id] = GuildQueue()
