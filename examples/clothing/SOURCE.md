# Source of the demo photos

The 50 photos in `photos/` come from the **Clothing dataset** by Alexey Grigorev and contributors:
<https://github.com/alexeygrigorev/clothing-dataset>

- **License:** [CC0 1.0 Universal](https://github.com/alexeygrigorev/clothing-dataset/blob/master/LICENSE) —
  public domain dedication; the dataset's README says it may be used for any purpose, including commercial.
  Attribution is not required; it is given here anyway.
- **Files:** copied unchanged (JPEG, about 400–650 px), file names are the dataset's own image ids.
- **Labels:** `labels.csv` holds the dataset's `label` and `kids` columns for these files. The contributor id
  column is left out. The dataset's class `Outwear` is called `Outerwear` in `categories.txt`.

## How the 50 were picked

1. Ten most frequent classes, leaving out `Not sure`, `Other` and `Skip`: T-Shirt, Longsleeve, Pants, Shoes,
   Shirt, Dress, Outwear, Shorts, Hat, Skirt.
2. Eight candidates per class by a seeded random draw (seed `20261201`), with one or two children's items per
   class where the class has enough of them. Children's items are therefore over-represented: 17 of 50 here,
   about 9% in the full dataset.
3. Candidates were dropped only for a visible brand logo, a date stamp, several items in one photo or a cluttered
   shot — never for being hard to classify. The first five remaining per class were kept.

The labels are the dataset's own and a few are debatable (for example, a blazer labelled `Longsleeve`).
They are kept as they are, so the measured accuracy is not tuned to the demo.
