Plugin: wiki
===
Lookup keywords in various online encyclopedias.

## Commands

### wiki
Usage: `!wiki [LANG] <keyword>`  
Lookup `keyword` on wikipedia in a given language. Defaults to `en`. Posts the article's title, linking to it, and the
first three sentences of its summary. The article of that title is posted (ignoring case, following redirects), if
there's none, the first one wikipedia's search finds, also for a misspelled keyword.

Example: lookup "Retour vers le futur" on the French wikipedia  
`!wiki fr Retour vers le futur`
> [Retour vers le futur](https://fr.wikipedia.org/wiki/Retour_vers_le_futur): Retour vers le futur (Back to the Future) est un film de science-fiction américain réalisé par Robert Zemeckis qui est sorti en 1985. L'intrigue du film relate les aventures de Marty McFly (Michael J. Fox), un adolescent qui voyage dans le passé à bord d'une machine à voyager dans le temps fabriquée par son ami le docteur Emmett Brown (Christopher Lloyd) à partir d'une voiture DeLorean DMC-12. …

Example: an unknown language falls back to `default_lang`, after a warning  
`!wiki xx Mad Max`
> Warning: invalid language specified, defaulting to en.

> [Mad Max](https://en.wikipedia.org/wiki/Mad_Max): Mad Max is an Australian media franchise created by George Miller and Byron Kennedy. It centres on a series of post-apocalyptic and dystopian action films. …

Example: an ambiguous keyword  
`!wiki Mercury`
> Error: Disambiguation. You may want to try Mercury (planet) | Mercury (element) | Mercury (mythology) | …

Example: a keyword without an article  
`!wiki xyzzyabcdefg`
> Error: No article found.

If wikipedia refuses a request because of too many of them, the bot tries again up to two times.
If wikipedia can't be reached, the bot answers `Error: Error connecting to wikipedia.`, if it answers with an error,
a redirect (they aren't followed) or more than 4 MB, `Error: Invalid response from wikipedia, try again later.`

### w
Usage: `!w <keyword>`  
Lookup `keyword` on en.wikipedia.org. Alias for `wiki en <keyword>`.

Example: `!w Mad Max`
> [Mad Max](https://en.wikipedia.org/wiki/Mad_Max): Mad Max is an Australian media franchise created by George Miller and Byron Kennedy. It centres on a series of post-apocalyptic and dystopian action films. …

### wd
Usage: `!wd <keyword>`  
Lookup `keyword` on de.wikipedia.org. Alias for `wiki de <keyword>`.

Example: `!wd Per Anhalter durch die Galaxis`
> [Per Anhalter durch die Galaxis](https://de.wikipedia.org/wiki/Per_Anhalter_durch_die_Galaxis): Per Anhalter durch die Galaxis, Originaltitel The Hitchhiker’s Guide to the Galaxy, auch Per Anhalter ins All, abgekürzt HHGTTG, HHGG oder H2G2, ist das bekannteste Werk des britischen Schriftstellers Douglas Adams. …

## Configuration
Sensible defaults can be provided in `wiki.yaml`:  
- `default_lang`: Language code the `wiki`-command uses by default. 

## External Requirements
- [aiohttp](https://pypi.org/project/aiohttp/) to query wikipedia's API

## Tests
`plugins/wiki/tests/test_wiki.py` checks the plugin against a local server answering like wikipedia's API:
```
.venv/bin/python plugins/wiki/tests/test_wiki.py
```
