# DocLoop protocol snapshot

The JSON files here are unmodified copies from
[docloop-spec at a3a3868](https://github.com/TATOAO/docloop-spec/tree/a3a3868cdf5d7da03ac16324f70209e757807707).
The upstream [license](LICENSE) and [notice](NOTICE) apply.

The renderer, editor and comparator use these files for offline validation.
The editor reads the operation names, target kinds, argument schemas and
shared types from catalog 0.2. It never evaluates the VBA examples.
The manifest schema is also included so tests can check the entry point
without a separate checkout.

To refresh the snapshot, copy the same relative paths from one reviewed
upstream revision. Update the revision here and rerun the protocol and
end-to-end tests before changing the declared capabilities.
