"""Read-only tables of strings that take a fraction of the memory of a dictionary."""

from array import array
from collections.abc import Iterable, Iterator, Sequence
from itertools import accumulate, batched, pairwise

# Strings packed at a time.
_BATCH_SIZE = 1024


class PackedStrings:
    """Strings kept one after another in UTF-8, and read by their number."""

    def __init__(self, strings: Iterable[str] = ()) -> None:
        self._text = bytearray()
        self._starts = array("I", [0])
        for batch in batched(strings, _BATCH_SIZE):
            self.extend(batch)

    def append(self, string: str) -> None:
        self._text += string.encode("utf-8", "surrogatepass")
        self._starts.append(len(self._text))

    def extend(self, strings: Sequence[str]) -> None:
        text = "".join(strings).encode("utf-8", "surrogatepass")
        sizes = map(len, strings)
        if not text.isascii():
            sizes = [len(string.encode("utf-8", "surrogatepass")) for string in strings]
        ends = accumulate(sizes, initial=self._starts.pop())
        self._starts.extend(ends)
        self._text += text

    def __len__(self) -> int:
        return len(self._starts) - 1

    def __iter__(self) -> Iterator[str]:
        text = self._text
        for first, last in pairwise(self._starts):
            yield text[first:last].decode("utf-8", "surrogatepass")

    def __getitem__(self, number: int) -> str:
        first, last = self._starts[number : number + 2]
        return self._text[first:last].decode("utf-8", "surrogatepass")

    def at(self, numbers: Iterable[int]) -> list[str]:
        """Return the strings with these numbers."""
        text, starts = self._text, self._starts
        return [
            text[starts[i] : starts[i + 1]].decode("utf-8", "surrogatepass")
            for i in numbers
        ]


class StringTable:
    """Strings that are found by their text, through a hash table.

    A string's number is its place in *strings*, which may repeat a string.
    """

    def __init__(self, strings: Iterable[str]) -> None:
        self._strings = PackedStrings()
        hashes = self._pack(strings)
        self._mask = (1 << len(hashes).bit_length()) - 1
        # The end of a hash is its bucket. The numbers in a bucket are linked, and 0
        # stands for none, so number i is kept as i + 1.
        self._first = array("I", [0]) * (self._mask + 1)
        self._next = array("I")
        self._link(hashes)

    def extend(self, strings: Iterable[str]) -> None:
        """Add strings that the table does not have yet, though they may repeat."""
        self._link(self._pack(strings))

    def _pack(self, strings: Iterable[str]) -> array[int]:
        """Store the text of *strings*, and return their hashes."""
        hashes = array("q")
        for batch in batched(strings, _BATCH_SIZE):
            self._strings.extend(batch)
            hashes.extend(map(hash, batch))
        return hashes

    def _link(self, hashes: array[int]) -> None:
        """Link the newest strings, the last one first, so that numbers rise."""
        mask, first, following = self._mask, self._first, self._next
        before = len(following)
        following.frombytes(bytes(following.itemsize * len(hashes)))
        for i in range(len(hashes) - 1, -1, -1):
            bucket = hashes[i] & mask
            number = before + i
            following[number] = first[bucket]
            first[bucket] = number + 1

    def __len__(self) -> int:
        return len(self._strings)

    def __iter__(self) -> Iterator[str]:
        return iter(self._strings)

    def __getitem__(self, number: int) -> str:
        return self._strings[number]

    def at(self, numbers: Iterable[int]) -> list[str]:
        """Return the strings with these numbers."""
        return self._strings.at(numbers)

    def __contains__(self, string: str) -> bool:
        return bool(self.find(string))

    def find(self, string: str) -> list[int]:
        """Return the numbers of *string* in rising order, none if it is missing."""
        number = self._first[hash(string) & self._mask]
        if not number:
            return []
        encoded = string.encode("utf-8", "surrogatepass")
        text, starts = self._strings._text, self._strings._starts
        following = self._next
        found = []
        while number:
            end = starts[number]
            number -= 1
            if text[starts[number] : end] == encoded:
                found.append(number)
            number = following[number]
        return found
