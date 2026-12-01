Plugin: wiki
===
Lookup keywords in various online encyclopedias.

## Commands

### wiki
Usage: `wiki [LANG] <keyword>`  
Lookup `keyword` on wikipedia in a given language. Defaults to `en`. Posts the article's title, linking to it, and the
first three sentences of its summary.

Example: lookup "Matrix" on the French wikipedia  
`wiki fr Matrix`
> [Matrice (mathématiques)](https://fr.wikipedia.org/wiki/Matrice_(math%C3%A9matiques)): En mathématiques, les matrices sont des tableaux d'éléments (nombres, caractères) qui servent à interpréter en termes calculatoires, et donc opérationnels, les résultats théoriques de l'algèbre linéaire et même de l'algèbre bilinéaire. …

Example: an unknown language falls back to `default_lang`, after a warning  
`wiki xx Matrix`
> Warning: invalid language specified, defaulting to en.

> [The Matrix](https://en.wikipedia.org/wiki/The_Matrix): The Matrix is a 1999 science fiction–action film written and directed by the Wachowskis. …

Example: an ambiguous keyword  
`wiki Mercury`
> Error: Disambiguation. You may want to try Mercury (planet) | Mercury (element) | Mercury (mythology) | …

Example: a keyword without an article  
`wiki xyzzyabcdefg`
> Error: No article found.

If wikipedia can't be reached, the bot answers `Error: Error connecting to wikipedia.`, if it answers with an error,
`Error: Invalid response from wikipedia, try again later.`

### w
Usage: `w <keyword>`  
Lookup `keyword` on en.wikipedia.org. Alias for `wiki en <keyword>`.

Example: `w Matrix`
> [The Matrix](https://en.wikipedia.org/wiki/The_Matrix): The Matrix is a 1999 science fiction–action film written and directed by the Wachowskis. …

### wd
Usage: `wd <keyword>`  
Lookup `keyword` on de.wikipedia.org. Alias for `wiki de <keyword>`.

Example: `wd Python`
> [Python (Programmiersprache)](https://de.wikipedia.org/wiki/Python_(Programmiersprache)): Python ([ˈpʰaɪθn̩], [ˈpʰaɪθɑn], auf Deutsch auch [ˈpʰyːtɔn]) ist eine universell nutzbare, üblicherweise interpretierte, höhere Programmiersprache. …

## Configuration
Sensible defaults can be provided in `wiki.yaml`:  
- `default_lang`: Language code the `wiki`-command uses by default. 

## External Requirements
None
