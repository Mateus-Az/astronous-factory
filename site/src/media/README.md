# Media

A file here is an approved file. While a name has no file, the page draws a placeholder of the same shape. Names follow
`<name>-<width>.<format>`, and the page builds each `srcset` from the widths it finds, so no list of widths is written in the code.

| Kind | Name | Formats | Widths today |
|---|---|---|---|
| Photograph | `queue`, `build`, `gate`, `review`, `batch`, `evidence`, `approval` (3:2); `scale` (16:9) | `avif`, `webp` | 900, 1600, 2560 |
| Poster of the film | `hero` (16:9) | `avif`, `webp` | 800, 1600 |
| Film | `hero` | `webm`, `mp4` | 960, 1920 |

Create the photographs from the approved originals, never larger than the original:

```sh
uv run --with pillow python scripts/optimize_images.py <folder-with-png-files> hero queue build
```

Copy the film as it is, with no sound and no metadata. Add the tool and the date of each file to `PROVENANCE.md`.
