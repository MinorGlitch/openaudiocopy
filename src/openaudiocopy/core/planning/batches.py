"""Group connected files so each source track is read once per pass."""

from dataclasses import dataclass

from openaudiocopy.core.models.output import AudioFile, OutputLayout


@dataclass(frozen=True, slots=True)
class OutputBatch:
    files: tuple[AudioFile, ...]
    tracks: tuple[int, ...]


def output_batches(output: OutputLayout) -> tuple[OutputBatch, ...]:
    batches: list[OutputBatch] = []
    for file in output.files:
        numbers = tuple(dict.fromkeys(span.track_number for span in file.spans))
        if batches and set(numbers) & set(batches[-1].tracks):
            previous = batches.pop()
            batches.append(
                OutputBatch(
                    previous.files + (file,),
                    tuple(sorted(set(previous.tracks + numbers))),
                )
            )
        else:
            batches.append(OutputBatch((file,), numbers))
    numbers = [number for batch in batches for number in batch.tracks]
    if numbers != sorted(set(numbers)):
        raise ValueError("Output batches must read tracks once in disc order")
    return tuple(batches)
