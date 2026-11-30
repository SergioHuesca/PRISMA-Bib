# scopus_rdf fixtures

Abstract Retrieval `view=META` answered as `application/rdf+xml` (#502).

- `abstract_meta_*.rdf` are **sanitised recordings**. Each is the output of
  `tests/fixtures/sanitise_rdf.py` run once over a real response, which stays outside the
  repository. All prose (titles, keywords, venues, publishers, affiliation and subject labels)
  becomes a numbered placeholder such as `Title 1` or `Affiliation 2`, which depends on the
  order of appearance and never on the text. Names, identifiers and id-bearing URLs are
  synthetic. The citation count is always 1, reference years are always 2000, and the cover
  date keeps its year with an invented day (`-06-15`). ASJC codes, document-type codes,
  the cover and copyright year and the open-access flags are kept. Ids are consistent inside a
  file (the record's `api:eid` is the same synthetic EID in the `about` URL, `dc:identifier`,
  `api:scopusId` and `api:scopusPage`). The file name
  says what shape the record has (DOI or none, authors, affiliations, keywords, references).
- `synthetic_*` are **hand-written, not recordings**: `synthetic_403.json` and
  `synthetic_429.json` (service-error bodies, for a 403 and a 429 answer),
  `synthetic_malformed.rdf` (a body cut off mid-document) and `synthetic_doctype.rdf`
  (declares a DOCTYPE and an entity). Their ids and text are invented.

No search recording lives here. To add a fixture, run `write_rdf_fixture` (it refuses on
anything it does not know and writes nothing then), and have a second reviewer read the file
before it is committed.
