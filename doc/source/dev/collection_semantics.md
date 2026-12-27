# Collection Semantics

This document describes the semantics around working with Galaxy dataset collections.
In particular it describes how they operate within Galaxy tools and workflows.

:::{admonition} You Probably Don't Need to Read This
:class: caution

Any significantly sophisticated workflow language will have ways to collect data
into arrays or vectors or dictionaries and apply operations across this data (mapping)
or reduce the dimensionality of this data (reductions). Typically, this is explicitly
annotated with map functions or for loops. Galaxy however is designed to be a point
and click interface for connecting steps and running tools. It is important that steps
just connect and just do the most natural thing - and this is what Galaxy does.
This document just provides a mathematical formalism to that "what should just
intuitively work" that can be used to document test cases and help with implementation.
This is reference documentation not user documentation, Galaxy should just work.
:::

## Mapping

If a tool consumes a simple dataset parameter and produces a simple dataset parameter,
then any collection type may be "mapped over" the data input to that tool. The result of
that is the tool being applied to each element of the collection and "implicit collections"
being created from the outputs that are produced from those operations. Those implicit
collections have the same element identifiers in the same order as the input collection that is
mapped over. Each element of the implicit collections correspond to their own job and
Galaxy very naturally and intuitively parallelizes jobs without extra work from the user
and without any knowledge of the tool.


(BASIC_MAPPING_PAIRED)=
(BASIC_MAPPING_PAIRED_OR_UNPAIRED_PAIRED)=
(BASIC_MAPPING_PAIRED_OR_UNPAIRED_UNPAIRED)=
(BASIC_MAPPING_LIST)=
<details><summary>Examples</summary>

:::{admonition} Example: `BASIC_MAPPING_PAIRED` 
:class: note

Assuming,

* $ d_f $, $ d_r $ are datasets
* $ tool \text{ is } (i: \text{ dataset }) \Rightarrow \{ o: \text{ dataset } \} $
* $ C $ is $ \text{CollectionInstance<}\text{paired},\left\{ \text{ forward }=d_f, \text{ reverse }=d_r \right\}\text{>} $


then

$$tool(i=\text{mapOver}(C)) \mapsto \left\{o: \text{collection}<\text{paired},\left\{\text{forward}=tool(i=d_f)[o], \text{reverse}=tool(i=d_r)[o]\right\}>\right\}$$

:::



:::{admonition} Example: `BASIC_MAPPING_PAIRED_OR_UNPAIRED_PAIRED` 
:class: note

Assuming,

* $ d_f $, $ d_r $ are datasets
* $ tool \text{ is } (i: \text{ dataset }) \Rightarrow \{ o: \text{ dataset } \} $
* $ C $ is $ \text{CollectionInstance<}\text{paired\_or\_unpaired},\left\{ \text{ forward }=d_f, \text{ reverse }=d_r \right\}\text{>} $


then

$$tool(i=\text{mapOver}(C)) \mapsto \left\{o: \text{collection}<\text{paired\_or\_unpaired},\left\{\text{forward}=tool(i=d_f)[o], \text{reverse}=tool(i=d_r)[o]\right\}>\right\}$$

:::



:::{admonition} Example: `BASIC_MAPPING_PAIRED_OR_UNPAIRED_UNPAIRED` 
:class: note

Assuming,

* $ d_u $ is a dataset
* $ tool \text{ is } (i: \text{ dataset }) \Rightarrow \{ o: \text{ dataset } \} $
* $ C $ is $ \text{CollectionInstance<}\text{paired\_or\_unpaired},\left\{ \text{ unpaired }=d_u \right\}\text{>} $


then

$$tool(i=\text{mapOver}(C)) \mapsto \left\{o: \text{collection}<\text{paired\_or\_unpaired},\left\{\text{unpaired}=tool(i=d_u)[o]\right\}>\right\}$$

:::



:::{admonition} Example: `BASIC_MAPPING_LIST` 
:class: note

Assuming,

* $ d_1,...,d_n $ are datasets
* $ tool \text{ is } (i: \text{ dataset }) \Rightarrow \{ o: \text{ dataset } \} $
* $ C $ is $ \text{CollectionInstance<}\text{list},\left\{ \text{ i1 }=d_1, ..., \text{ in }=d_n \right\}\text{>} $


then

$$tool(i=\text{mapOver}(C)) \mapsto \left\{o: \text{collection}<\text{list},\left\{\text{i1}=tool(i=d_1)[o],...,\text{in}=tool(i=d_n)[o]\right\}>\right\}$$

:::



</details><br>



The above description of mapping over inputs works naturally and as expected for
nested collections.


(NESTED_LIST_MAPPING)=
(BASIC_MAPPING_LIST_PAIRED_OR_UNPAIRED)=
<details><summary>Examples</summary>

:::{admonition} Example: `NESTED_LIST_MAPPING` 
:class: note

Assuming,

* $ d_1,...,d_n $ are datasets
* $ tool \text{ is } (i: \text{ dataset }) \Rightarrow \{ o: \text{ dataset } \} $
* $ C $ is $ \text{CollectionInstance<}\text{list}:\text{list},\left\{ \text{ o1 }=\left\{ \text{ inner }=d_1 \right\}, ..., \text{ on }=\left\{ \text{ inner }=d_n \right\} \right\}\text{>} $


then

$$tool(i=\text{mapOver}(C)) \mapsto \left\{o: \text{collection}<\text{list}:\text{list},\left\{\text{o1}=\left\{\text{inner}=tool(i=d_1)[o]\right\},...,\text{on}=\left\{\text{inner}=tool(i=d_n)[o]\right\}\right\}>\right\}$$

:::



:::{admonition} Example: `BASIC_MAPPING_LIST_PAIRED_OR_UNPAIRED` 
:class: note

Assuming,

* $ d_f $, $ d_r $ are datasets
* $ tool \text{ is } (i: \text{ dataset }) \Rightarrow \{ o: \text{ dataset } \} $
* $ C $ is $ \text{CollectionInstance<}\text{list}:\text{paired\_or\_unpaired},\left\{ \text{ el1 }=\left\{ \text{ forward }=d_f, \text{ reverse }=d_r \right\} \right\}\text{>} $


then

$$tool(i=\text{mapOver}(C)) \mapsto \left\{o: \text{collection}<\text{list}:\text{paired\_or\_unpaired},\left\{\text{el1}=\left\{\text{forward}=tool(i=d_f)[o], \text{reverse}=tool(i=d_r)[o]\right\}\right\}>\right\}$$

:::



</details><br>




For tools with multiple data inputs, the tool can be executed with individual
datasets for the non-mapped over input and each tool execution will just be executed
with that dataset. The dataset not mapped over serves as the input for each execution.


(BASIC_MAPPING_INCLUDING_SINGLE_DATASET)=
<details><summary>Examples</summary>

:::{admonition} Example: `BASIC_MAPPING_INCLUDING_SINGLE_DATASET` 
:class: note

Assuming,

* $ d_1,...,d_n $, $ d_o $ are datasets
* $ tool \text{ is } (i: \text{ dataset }, i2: \text{ dataset }) \Rightarrow \{ o: \text{ dataset } \} $
* $ C $ is $ \text{CollectionInstance<}\text{list},\left\{ \text{ i1 }=d_1, ..., \text{ in }=d_n \right\}\text{>} $


then

$$tool(i=\text{mapOver}(C), i2=d_o) \mapsto \left\{o: \text{collection}<\text{list},\left\{\text{i1}=tool(i=d_1, i2=d_o)[o],...,\text{in}=tool(i=d_n, i2=d_o)[o]\right\}>\right\}$$

:::



</details><br>



If a tool consumes two input datasets and produces one output dataset, you can map two
collections with identical structure (same element identifiers in the same order) over
the respective inputs and the result is an implicit collection with the same structure
as the inputs and where each output in the implicit collection corresponds to the tool
being executed with the two inputs corresponding to that position in the input
collections.

Empty collections follow the same rule. An empty ``list`` can be mapped over along with
another empty ``list``, which runs no jobs and produces an empty ``list``. It cannot be
matched with a ``list`` that has elements, or with an empty ``list:paired``.

The default behavior here is the collections are linked and the act of mapping over
inputs to the tool are sort of a flat map or a dot product. No extra dimensionality
in the resulting collections.

From a user perspective this means if you start with a collection and apply a bunch
of map over operations on tools - the results will all continue to match and work together
very naturally - again without extra work by the user and without extra knowledge
by the tool author.


(BASIC_MAPPING_TWO_INPUTS_WITH_IDENTICAL_STRUCTURE)=
<details><summary>Examples</summary>

:::{admonition} Example: `BASIC_MAPPING_TWO_INPUTS_WITH_IDENTICAL_STRUCTURE` 
:class: note

Assuming,

* $ d1_1,...,d1_n $, $ d2_1,...,d2_n $ are datasets
* $ tool \text{ is } (i: \text{ dataset }, i2: \text{ dataset }) \Rightarrow \{ o: \text{ dataset } \} $
* $ C1 $ is $ \text{CollectionInstance<}\text{list},\left\{ \text{ i1 }=d1_1, ..., \text{ in }=d1_n \right\}\text{>} $
* $ C2 $ is $ \text{CollectionInstance<}\text{list},\left\{ \text{ i1 }=d2_1, ..., \text{ in }=d2_n \right\}\text{>} $


then

$$tool(i=\text{mapOver}(C1), i2=\text{mapOver}(C2)) \mapsto \left\{o: \text{collection}<\text{list},\left\{\text{i1}=tool(i=d1_1, i2=d2_1)[o],...,\text{in}=tool(i=d1_n, i2=d2_n)[o]\right\}>\right\}$$

:::



</details><br>



## Reduction

Not all tool executions result in implicit collections and mapping
over inputs. Tool inputs of ``type`` ``data_collection`` can consume
collections directly and do not necessarily result in mapping over.

Tools that consume collections and output datasets effectively
reduce the dimension of the Galaxy data structure. When used at runtime
this is often referred to as a "reduction" in the code.


(COLLECTION_INPUT_PAIRED)=
(COLLECTION_INPUT_LIST)=
(COLLECTION_INPUT_PAIRED_OR_UNPAIRED)=
(COLLECTION_INPUT_LIST_PAIRED_OR_UNPAIRED)=
<details><summary>Examples</summary>

:::{admonition} Example: `COLLECTION_INPUT_PAIRED` 
:class: note

Assuming,

* $ d_f $, $ d_r $ are datasets
* $ tool \text{ is } (i: \text{ collection<paired> }) \Rightarrow \{ o: \text{ dataset } \} $
* $ C $ is $ \text{CollectionInstance<}\text{paired},\left\{ \text{ forward }=d_f, \text{ reverse }=d_r \right\}\text{>} $


then

$$tool(i=C) \rightarrow \left\{o: \text{dataset}\right\}$$

:::



:::{admonition} Example: `COLLECTION_INPUT_LIST` 
:class: note

Assuming,

* $ d_1,...,d_n $ are datasets
* $ tool \text{ is } (i: \text{ collection<list> }) \Rightarrow \{ o: \text{ dataset } \} $
* $ C $ is $ \text{CollectionInstance<}\text{list},\left\{ \text{ el1 }=d_1, ..., \text{ eln }=d_n \right\}\text{>} $


then

$$tool(i=C) \rightarrow \left\{o: \text{dataset}\right\}$$

:::



:::{admonition} Example: `COLLECTION_INPUT_PAIRED_OR_UNPAIRED` 
:class: note

Assuming,

* $ d_f $, $ d_r $ are datasets
* $ tool \text{ is } (i: \text{ collection<paired\_or\_unpaired> }) \Rightarrow \{ o: \text{ dataset } \} $
* $ C $ is $ \text{CollectionInstance<}\text{paired\_or\_unpaired},\left\{ \text{ forward }=d_f, \text{ reverse }=d_r \right\}\text{>} $


then

$$tool(i=C) \rightarrow \left\{o: \text{dataset}\right\}$$

:::



:::{admonition} Example: `COLLECTION_INPUT_LIST_PAIRED_OR_UNPAIRED` 
:class: note

Assuming,

* $ d_f $, $ d_r $ are datasets
* $ tool \text{ is } (i: \text{ collection<list:paired\_or\_unpaired> }) \Rightarrow \{ o: \text{ dataset } \} $
* $ C $ is $ \text{CollectionInstance<}\text{list}:\text{paired\_or\_unpaired},\left\{ \text{ el1 }=\left\{ \text{ forward }=d_f, \text{ reverse }=d_r \right\} \right\}\text{>} $


then

$$tool(i=C) \rightarrow \left\{o: \text{dataset}\right\}$$

:::



</details><br>



For nested collections where each rank is a ``list`` or a ``paired`` collection,
then collection inputs must match every part of the collection type input definition.


(COLLECTION_INPUT_LIST_NOT_CONSUMES_PAIRS)=
(COLLECTION_INPUT_PAIRED_NOT_CONSUMES_LIST)=
(COLLECTION_INPUT_LIST_PAIRED_NOT_CONSUMES_PAIRED_PAIRED)=
(COLLECTION_INPUT_LIST_PAIRED_OR_NOT_PAIRED_NOT_CONSUMES_PAIRED_PAIRED)=
(COLLECTION_INPUT_LIST_PAIRED_OR_UNPAIRED_NOT_CONSUMES_PAIRED)=
(COLLECTION_INPUT_LIST_PAIRED_OR_UNPAIRED_NOT_CONSUMES_PAIRED_OR_UNPAIRED)=
<details><summary>Examples</summary>

:::{admonition} Example: `COLLECTION_INPUT_LIST_NOT_CONSUMES_PAIRS` 
:class: note

Assuming,

* $ d_f $, $ d_r $ are datasets
* $ tool \text{ is } (i: \text{ collection<list> }) \Rightarrow \{ o: \text{ dataset } \} $
* $ C $ is $ \text{CollectionInstance<}\text{paired},\left\{ \text{ forward }=d_f, \text{ reverse }=d_r \right\}\text{>} $


then

$$tool(i=C)\text{ is invalid}$$

:::



:::{admonition} Example: `COLLECTION_INPUT_PAIRED_NOT_CONSUMES_LIST` 
:class: note

Assuming,

* $ d_1,...,d_n $ are datasets
* $ tool \text{ is } (i: \text{ collection<paired> }) \Rightarrow \{ o: \text{ dataset } \} $
* $ C $ is $ \text{CollectionInstance<}\text{list},\left\{ \text{ i1 }=d_1, ..., \text{ in }=d_n \right\}\text{>} $


then

$$tool(i=C)\text{ is invalid}$$

:::



:::{admonition} Example: `COLLECTION_INPUT_LIST_PAIRED_NOT_CONSUMES_PAIRED_PAIRED` 
:class: note

Assuming,

* $ d_f $, $ d_r $ are datasets
* $ tool \text{ is } (i: \text{ collection<list:paired> }) \Rightarrow \{ o: \text{ dataset } \} $
* $ C $ is $ \text{CollectionInstance<}\text{paired}:\text{paired},\left\{ \text{ forward }=\left\{ \text{ forward }=d_f, \text{ reverse }=d_r \right\}, \text{ reverse }=\left\{ \text{ forward }=d_f, \text{ reverse }=d_r \right\} \right\}\text{>} $


then

$$tool(i=C)\text{ is invalid}$$

:::



:::{admonition} Example: `COLLECTION_INPUT_LIST_PAIRED_OR_NOT_PAIRED_NOT_CONSUMES_PAIRED_PAIRED` 
:class: note

Assuming,

* $ d_f $, $ d_r $ are datasets
* $ tool \text{ is } (i: \text{ collection<list:paired\_or\_unpaired> }) \Rightarrow \{ o: \text{ dataset } \} $
* $ C $ is $ \text{CollectionInstance<}\text{paired}:\text{paired},\left\{ \text{ forward }=\left\{ \text{ forward }=d_f, \text{ reverse }=d_r \right\}, \text{ reverse }=\left\{ \text{ forward }=d_f, \text{ reverse }=d_r \right\} \right\}\text{>} $


then

$$tool(i=C)\text{ is invalid}$$

:::



:::{admonition} Example: `COLLECTION_INPUT_LIST_PAIRED_OR_UNPAIRED_NOT_CONSUMES_PAIRED` 
:class: note

Assuming,

* $ d_f $, $ d_r $ are datasets
* $ tool \text{ is } (i: \text{ collection<list:paired\_or\_unpaired> }) \Rightarrow \{ o: \text{ dataset } \} $
* $ C $ is $ \text{CollectionInstance<}\text{paired},\left\{ \text{ forward }=d_f, \text{ reverse }=d_r \right\}\text{>} $


then

$$tool(i=C)\text{ is invalid}$$

:::



:::{admonition} Example: `COLLECTION_INPUT_LIST_PAIRED_OR_UNPAIRED_NOT_CONSUMES_PAIRED_OR_UNPAIRED` 
:class: note

Assuming,

* $ d_f $, $ d_r $ are datasets
* $ tool \text{ is } (i: \text{ collection<list:paired\_or\_unpaired> }) \Rightarrow \{ o: \text{ dataset } \} $
* $ C $ is $ \text{CollectionInstance<}\text{paired\_or\_unpaired},\left\{ \text{ forward }=d_f, \text{ reverse }=d_r \right\}\text{>} $


then

$$tool(i=C)\text{ is invalid}$$

:::



</details><br>



In addition to explicit collection inputs, tool inputs of ``type`` ``data``
where ``multiple="true"`` can consume lists directly. This is likewise a
"reduction" and does not result in implicit collection creation.


(LIST_REDUCTION)=
<details><summary>Examples</summary>

:::{admonition} Example: `LIST_REDUCTION` 
:class: note

Assuming,

* $ d_1,...,d_n $ are datasets
* $ tool \text{ is } (i: \text{ dataset<multiple=true> }) \Rightarrow \{ o: \text{ dataset } \} $
* $ C $ is $ \text{CollectionInstance<}\text{list},\left\{ \text{ i1 }=d_1, ..., \text{ in }=d_n \right\}\text{>} $


then

$$tool(i=C) == tool(i=[d_1,...,d_n])$$

:::



</details><br>



Paired collections cannot be reduced this way. ``paired`` is not meant
to represent a list/array/vector data structure - it is more like a tuple.


(PAIRED_REDUCTION_INVALID)=
(PAIRED_OR_UNPAIRED_REDUCTION_INVALID)=
<details><summary>Examples</summary>

:::{admonition} Example: `PAIRED_REDUCTION_INVALID` 
:class: note

Assuming,

* $ d_f $, $ d_r $ are datasets
* $ tool \text{ is } (i: \text{ dataset<multiple=true> }) \Rightarrow \{ o: \text{ dataset } \} $
* $ C $ is $ \text{CollectionInstance<}\text{paired},\left\{ \text{ forward }=d_f, \text{ reverse }=d_r \right\}\text{>} $


then

$$tool(i=C)\text{ is invalid}$$

:::



:::{admonition} Example: `PAIRED_OR_UNPAIRED_REDUCTION_INVALID` 
:class: note

Assuming,

* $ d_f $, $ d_r $ are datasets
* $ tool \text{ is } (i: \text{ dataset<multiple=true> }) \Rightarrow \{ o: \text{ dataset } \} $
* $ C $ is $ \text{CollectionInstance<}\text{paired\_or\_unpaired},\left\{ \text{ forward }=d_f, \text{ reverse }=d_r \right\}\text{>} $


then

$$tool(i=C)\text{ is invalid}$$

:::



</details><br>



## Sub-collection Mapping

![](https://planemo.readthedocs.io/en/master/_images/subcollection_mapping_identifiers.svg)


(MAPPING_LIST_PAIRED_OVER_PAIRED)=
<details><summary>Examples</summary>

:::{admonition} Example: `MAPPING_LIST_PAIRED_OVER_PAIRED` 
:class: note

Assuming,

* $ d_f $, $ d_r $ are datasets
* $ tool \text{ is } (i: \text{ collection<paired> }) \Rightarrow \{ o: \text{ dataset } \} $
* $ C $ is $ \text{CollectionInstance<}\text{list}:\text{paired},\left\{ \text{ el1 }=\left\{ \text{ forward }=d_f, \text{ reverse }=d_r \right\} \right\}\text{>} $
* $ C\_PAIRED $ is $ \text{CollectionInstance<}\text{paired},\left\{ \text{ forward }=d_f, \text{ reverse }=d_r \right\}\text{>} $


then

$$tool(i=\text{mapOver}(C, '\text{paired}')) \mapsto \left\{o: \text{collection}<\text{list},\left\{\text{el1}=tool(i=C\_PAIRED)[o]\right\}>\right\}$$

:::



</details><br>



The natural extension of multiple data input parameters consuming list collections as described
above when discussing reductions is that nested lists of lists (``list:list``) can be mapped
over a multiple data input parameter. Each nested list will be reduced by this operation but the
results will be mapped over. The result will be a list with the same structure as the outer list
of the input collection.


(NESTED_LIST_REDUCTION)=
<details><summary>Examples</summary>

:::{admonition} Example: `NESTED_LIST_REDUCTION` 
:class: note

Assuming,

* $ d_1,...,d_n $ are datasets
* $ tool \text{ is } (i: \text{ dataset<multiple=true> }) \Rightarrow \{ o: \text{ dataset } \} $
* $ C $ is $ \text{CollectionInstance<}\text{list}:\text{list},\left\{ \text{ o1 }=\left\{ \text{ inner }=d_1 \right\}, ..., \text{ on }=\left\{ \text{ inner }=d_n \right\} \right\}\text{>} $


then

$$tool(i=\text{mapOver}(C, '\text{list}')) \mapsto \left\{o: \text{collection}<\text{list},\left\{\text{o1}=tool(i=[d_1])[o],...,\text{on}=tool(i=[d_n])[o]\right\}>\right\}$$

:::



</details><br>



Just as a paired collection won't be reduced by a multiple data input, any sort of nested
collection ending in a paired collection cannot be mapped over such an input. So a multiple
data input parameter cannot be mapped over by a list of pairs (``list:paired``) for instance.


(LIST_PAIRED_REDUCTION_INVALID)=
(LIST_PAIRED_OR_UNPAIRED_REDUCTION_INVALID)=
<details><summary>Examples</summary>

:::{admonition} Example: `LIST_PAIRED_REDUCTION_INVALID` 
:class: note

Assuming,

* $ d_f $, $ d_r $ are datasets
* $ tool \text{ is } (i: \text{ dataset<multiple=true> }) \Rightarrow \{ o: \text{ dataset } \} $
* $ C $ is $ \text{CollectionInstance<}\text{list}:\text{paired},\left\{ \text{ el1 }=\left\{ \text{ forward }=d_f, \text{ reverse }=d_r \right\} \right\}\text{>} $


then

$$tool(i=\text{mapOver}(C, '\text{paired}'))\text{ is invalid}$$

:::



:::{admonition} Example: `LIST_PAIRED_OR_UNPAIRED_REDUCTION_INVALID` 
:class: note

Assuming,

* $ d_f $, $ d_r $ are datasets
* $ tool \text{ is } (i: \text{ dataset<multiple=true> }) \Rightarrow \{ o: \text{ dataset } \} $
* $ C $ is $ \text{CollectionInstance<}\text{list}:\text{paired\_or\_unpaired},\left\{ \text{ el1 }=\left\{ \text{ forward }=d_f, \text{ reverse }=d_r \right\} \right\}\text{>} $


then

$$tool(i=\text{mapOver}(C, '\text{paired\_or\_unpaired}'))\text{ is invalid}$$

:::



</details><br>



## paired_or_unpaired Collections

The collection type ``paired_or_unpaired`` is meant to serve as a stand-in for
an entity that can be either a single dataset or what is effectively a ``paired``
dataset collection. These collections either have one element with identifier
``unpaired`` or two elements with identifiers ``forward`` and ``reverse``.

Tools can declare a data_collection input with collection type ``paired_or_unpaired``
and that input will consume either an explicit ``paired_or_unpaired`` collection
normally or can consume a ``paired`` input.


(PAIRED_OR_UNPAIRED_CONSUMES_PAIRED)=
<details><summary>Examples</summary>

:::{admonition} Example: `PAIRED_OR_UNPAIRED_CONSUMES_PAIRED` 
:class: note

Assuming,

* $ d_f $, $ d_r $ are datasets
* $ tool \text{ is } (i: \text{ collection<paired\_or\_unpaired> }) \Rightarrow \{ o: \text{ dataset } \} $
* $ C $ is $ \text{CollectionInstance<}\text{paired},\left\{ \text{ forward }=d_f, \text{ reverse }=d_r \right\}\text{>} $
* $ C_AS_MIXED = CollectionInstance<\text{paired\_or\_unpaired}, \left\{\text{forward}: d_f, \text{reverse}: d_r\right\}> $


then

$$tool(i=C) == tool(i=C_AS_MIXED)$$

:::



</details><br>




The inverse of this doesn't work intentionally. In some ways a ``paired`` collection
acts as a ``paired_or_unpaired`` collection but a ``paired_or_unpaired`` is not a paired
collection. This makes a lot of sense in terms of tools - a tool consuming a ``paired``
dataset expects to find both a ``forward`` and ``reverse`` element but these may not exist
in ``paired_or_unpaired`` collection.


(PAIRED_OR_UNPAIRED_NOT_CONSUMED_BY_PAIRED)=
<details><summary>Examples</summary>

:::{admonition} Example: `PAIRED_OR_UNPAIRED_NOT_CONSUMED_BY_PAIRED` 
:class: note

Assuming,

* $ d_f $, $ d_r $ are datasets
* $ tool \text{ is } (i: \text{ collection<paired> }) \Rightarrow \{ o: \text{ dataset } \} $
* $ C $ is $ \text{CollectionInstance<}\text{paired\_or\_unpaired},\left\{ \text{ forward }=d_f, \text{ reverse }=d_r \right\}\text{>} $


then

$$tool(i=C)\text{ is invalid}$$

:::



</details><br>




The same logic holds for mapping, lists of paired datasets (``list:paired``) can be mapped over these
``paired_or_unpaired`` inputs and mixed lists of pairs (``list:paired_or_unpaired``) cannot
be mapped over a ``paired`` input. Following the same logic, ``list:paired_or_unpaired`` cannot
be mapped over a ``list`` input or multiple data input.


(MAPPING_LIST_PAIRED_OVER_PAIRED_OR_UNPAIRED)=
(PAIRED_OR_UNPAIRED_NOT_CONSUMED_BY_PAIRED_WHEN_MAPPING)=
(PAIRED_OR_UNPAIRED_NOT_CONSUMED_BY_LIST_WHEN_MAPPING)=
<details><summary>Examples</summary>

:::{admonition} Example: `MAPPING_LIST_PAIRED_OVER_PAIRED_OR_UNPAIRED` 
:class: note

Assuming,

* $ d_f $, $ d_r $ are datasets
* $ tool \text{ is } (i: \text{ collection<paired\_or\_unpaired> }) \Rightarrow \{ o: \text{ dataset } \} $
* $ C $ is $ \text{CollectionInstance<}\text{list}:\text{paired},\left\{ \text{ el }=\left\{ \text{ forward }=d_f, \text{ reverse }=d_r \right\} \right\}\text{>} $
* $ C_AS_MIXED $ is $ \text{CollectionInstance<}\text{list}:\text{paired\_or\_unpaired},\left\{ \text{ el }=\left\{ \text{ forward }=d_f, \text{ reverse }=d_r \right\} \right\}\text{>} $


then

$$tool(i=\text{mapOver}(C)) == tool(i=\text{mapOver}(C_AS_MIXED))$$

:::



:::{admonition} Example: `PAIRED_OR_UNPAIRED_NOT_CONSUMED_BY_PAIRED_WHEN_MAPPING` 
:class: note

Assuming,

* $ d_f $, $ d_r $ are datasets
* $ tool \text{ is } (i: \text{ collection<paired> }) \Rightarrow \{ o: \text{ dataset } \} $
* $ C $ is $ \text{CollectionInstance<}\text{list}:\text{paired\_or\_unpaired},\left\{ \text{ el }=\left\{ \text{ forward }=d_f, \text{ reverse }=d_r \right\} \right\}\text{>} $


then

$$tool(i=\text{mapOver}(C))\text{ is invalid}$$

:::



:::{admonition} Example: `PAIRED_OR_UNPAIRED_NOT_CONSUMED_BY_LIST_WHEN_MAPPING` 
:class: note

Assuming,

* $ d_f $, $ d_r $ are datasets
* $ tool \text{ is } (i: \text{ collection<list> }) \Rightarrow \{ o: \text{ dataset } \} $
* $ C $ is $ \text{CollectionInstance<}\text{list}:\text{paired\_or\_unpaired},\left\{ \text{ el }=\left\{ \text{ forward }=d_f, \text{ reverse }=d_r \right\} \right\}\text{>} $


then

$$tool(i=\text{mapOver}(C))\text{ is invalid}$$

:::



</details><br>



This logic extends naturally into higher dimensional collections. A ``list:list:paired``
can be mapped over either a ``paired_or_unpaired`` input to produce a nested list (``list:list``)
or a ``list:paired_or_unpaired`` input to produce a flat list (``list``).


(MAPPING_LIST_LIST_PAIRED_OVER_PAIRED_OR_UNPAIRED)=
<details><summary>Examples</summary>

:::{admonition} Example: `MAPPING_LIST_LIST_PAIRED_OVER_PAIRED_OR_UNPAIRED` 
:class: note

Assuming,

* $ d_f $, $ d_r $ are datasets
* $ tool \text{ is } (i: \text{ collection<paired\_or\_unpaired> }) \Rightarrow \{ o: \text{ dataset } \} $
* $ C $ is $ \text{CollectionInstance<}\text{list}:\text{list}:\text{paired},\left\{ \text{ o1 }=\left\{ \text{ el1 }=\left\{ \text{ forward }=d_f, \text{ reverse }=d_r \right\} \right\} \right\}\text{>} $
* $ C_AS_MIXED $ is $ \text{CollectionInstance<}\text{list}:\text{list}:\text{paired\_or\_unpaired},\left\{ \text{ o1 }=\left\{ \text{ el1 }=\left\{ \text{ forward }=d_f, \text{ reverse }=d_r \right\} \right\} \right\}\text{>} $


then

$$tool(i=\text{mapOver}(C)) == tool(i=\text{mapOver}(C_AS_MIXED))$$

:::



</details><br>




In order for ``paired_or_unpaired`` collections to also act as a single dataset,
a flat list can be mapped over a such an input with a special sub collection mapping
type of 'single_datasets'.


(MAPPING_LIST_OVER_PAIRED_OR_UNPAIRED)=
<details><summary>Examples</summary>

:::{admonition} Example: `MAPPING_LIST_OVER_PAIRED_OR_UNPAIRED` 
:class: note

Assuming,

* $ d_1,...,d_n $ are datasets
* $ tool \text{ is } (i: \text{ collection<paired\_or\_unpaired> }) \Rightarrow \{ o: \text{ dataset } \} $
* $ C $ is $ \text{CollectionInstance<}\text{list},\left\{ \text{ i1 }=d_1, ..., \text{ in }=d_n \right\}\text{>} $
* $ C_AS_UNPAIRED_i = CollectionInstance<\text{paired\_or\_unpaired},\left\{\text{unpaired}=di\right\}> for i from 1...n $


then

$$tool(i=\text{mapOver}(C, '\text{single\_datasets}')) \mapsto \left\{o: \text{collection}<\text{list},\left\{\text{i1}=tool(i=C_AS_UNPAIRED_1)[o],...,\text{in}=tool(i=C_AS_UNPAIRED_n)[o]\right\}>\right\}$$

:::



</details><br>



This treatment of lists without pairing extends to nested structures naturally.
For instance, a list of list of datasets (``list:list``) can be mapped over a
``paired_or_unpaired`` input to produce a nested list of lists (``list:list``)
with a structure matching the input. Likewise, the nested list can be mapped over
a ``list:paired_or_unpaired`` input to produce a flat list with the same structure
as the outer list of the input.


(MAPPING_LIST_LIST_OVER_PAIRED_OR_UNPAIRED)=
(MAPPING_LIST_LIST_OVER_LIST_PAIRED_OR_UNPAIRED)=
<details><summary>Examples</summary>

:::{admonition} Example: `MAPPING_LIST_LIST_OVER_PAIRED_OR_UNPAIRED` 
:class: note

Assuming,

* $ d_1,...,d_n $ are datasets
* $ tool \text{ is } (i: \text{ collection<paired\_or\_unpaired> }) \Rightarrow \{ o: \text{ dataset } \} $
* $ C $ is $ \text{CollectionInstance<}\text{list}:\text{list},\left\{ \text{ o1 }=\left\{ \text{ inner }=d_1 \right\}, ..., \text{ on }=\left\{ \text{ inner }=d_n \right\} \right\}\text{>} $
* $ C_AS_UNPAIRED_j = CollectionInstance<\text{paired\_or\_unpaired},\left\{\text{unpaired}=dj\right\}> for each \text{dataset} dj in C $


then

$$tool(i=\text{mapOver}(C, '\text{single\_datasets}')) \mapsto \left\{o: \text{collection}<\text{list}:\text{list},\left\{\text{o1}=\left\{\text{inner}=tool(i=C_AS_UNPAIRED_1)[o]\right\},...,\text{on}=\left\{\text{inner}=tool(i=C_AS_UNPAIRED_n)[o]\right\}\right\}>\right\}$$

:::



:::{admonition} Example: `MAPPING_LIST_LIST_OVER_LIST_PAIRED_OR_UNPAIRED` 
:class: note

Assuming,

* $ d_1,...,d_n $ are datasets
* $ tool \text{ is } (i: \text{ collection<list:paired\_or\_unpaired> }) \Rightarrow \{ o: \text{ dataset } \} $
* $ C $ is $ \text{CollectionInstance<}\text{list}:\text{list},\left\{ \text{ o1 }=\left\{ \text{ inner }=d_1 \right\}, ..., \text{ on }=\left\{ \text{ inner }=d_n \right\} \right\}\text{>} $
* $ C_AS_LPU_i = \text{inner} \text{list} of C at position i, treated as \text{list}:\text{paired\_or\_unpaired} via \text{single\_datasets} $


then

$$tool(i=\text{mapOver}(C, '\text{list}:\text{paired\_or\_unpaired}')) \mapsto \left\{o: \text{collection}<\text{list},\left\{\text{o1}=tool(i=C_AS_LPU_1)[o],...,\text{on}=tool(i=C_AS_LPU_n)[o]\right\}>\right\}$$

:::



</details><br>



Due only to implementation time, the special casing of allowing paired_or_unpaired
act as both datasets and paired collections only works when it is the deepest
collection type. So while list:paired can be consumed by a list:paired_or_unpaired
input, a paired:list cannot be consumed by a paired_or_unpaired:list input though
it should be able to for consistency. We have focused our time on data structures
more likely to be used in actual Galaxy analyses given current and guessed future
usage.


## sample_sheet Collections

The collection type ``sample_sheet`` attaches typed, columnar metadata to each
element of a dataset collection. For mapping and type matching purposes,
``sample_sheet`` behaves identically to ``list`` - it can be mapped over tool
inputs, matched against ``list`` collection inputs, and composed with inner types
(``sample_sheet:paired``, ``sample_sheet:paired_or_unpaired``). The key asymmetry
is that while a ``sample_sheet`` output can satisfy a ``list`` input, a ``list``
output cannot satisfy a ``sample_sheet`` input - sample sheets carry metadata
that plain lists do not.


(SAMPLE_SHEET_MAPPING)=
(SAMPLE_SHEET_MATCHES_LIST)=
<details><summary>Examples</summary>

:::{admonition} Example: `SAMPLE_SHEET_MAPPING` 
:class: note

Assuming,

* $ d_1,...,d_n $ are datasets
* $ tool \text{ is } (i: \text{ dataset }) \Rightarrow \{ o: \text{ dataset } \} $
* $ C $ is $ \text{CollectionInstance<}\text{sample\_sheet},\left\{ \text{ i1 }=d_1, ..., \text{ in }=d_n \right\}\text{>} $


then

$$tool(i=\text{mapOver}(C)) \mapsto \left\{o: \text{collection}<\text{sample\_sheet},\left\{\text{i1}=tool(i=d_1)[o],...,\text{in}=tool(i=d_n)[o]\right\}>\right\}$$

:::



:::{admonition} Example: `SAMPLE_SHEET_MATCHES_LIST` 
:class: note

Assuming,

* $ d_1,...,d_n $ are datasets
* $ tool \text{ is } (i: \text{ collection<list> }) \Rightarrow \{ o: \text{ dataset } \} $
* $ C $ is $ \text{CollectionInstance<}\text{sample\_sheet},\left\{ \text{ i1 }=d_1, ..., \text{ in }=d_n \right\}\text{>} $


then

$$tool(i=C) \rightarrow \left\{o: \text{dataset}\right\}$$

:::



</details><br>



Sub-collection mapping works the same as for ``list`` composites. A
``sample_sheet:paired`` can be mapped over a ``paired`` collection input,
extracting each inner pair and producing a ``sample_sheet`` implicit output.


(SAMPLE_SHEET_PAIRED_MAPPING_OVER_PAIRED)=
(SAMPLE_SHEET_PAIRED_MATCHES_LIST_PAIRED)=
<details><summary>Examples</summary>

:::{admonition} Example: `SAMPLE_SHEET_PAIRED_MAPPING_OVER_PAIRED` 
:class: note

Assuming,

* $ d_f $, $ d_r $ are datasets
* $ tool \text{ is } (i: \text{ collection<paired> }) \Rightarrow \{ o: \text{ dataset } \} $
* $ C $ is $ \text{CollectionInstance<}\text{sample\_sheet}:\text{paired},\left\{ \text{ el1 }=\left\{ \text{ forward }=d_f, \text{ reverse }=d_r \right\} \right\}\text{>} $
* $ C\_PAIRED $ is $ \text{CollectionInstance<}\text{paired},\left\{ \text{ forward }=d_f, \text{ reverse }=d_r \right\}\text{>} $


then

$$tool(i=\text{mapOver}(C, '\text{paired}')) \mapsto \left\{o: \text{collection}<\text{sample\_sheet},\left\{\text{el1}=tool(i=C\_PAIRED)[o]\right\}>\right\}$$

:::



:::{admonition} Example: `SAMPLE_SHEET_PAIRED_MATCHES_LIST_PAIRED` 
:class: note

Assuming,

* $ d_f $, $ d_r $ are datasets
* $ tool \text{ is } (i: \text{ collection<list:paired> }) \Rightarrow \{ o: \text{ dataset } \} $
* $ C $ is $ \text{CollectionInstance<}\text{sample\_sheet}:\text{paired},\left\{ \text{ el1 }=\left\{ \text{ forward }=d_f, \text{ reverse }=d_r \right\} \right\}\text{>} $


then

$$tool(i=C) \rightarrow \left\{o: \text{dataset}\right\}$$

:::



</details><br>



The ``paired_or_unpaired`` integration rules carry over from ``list`` to
``sample_sheet``. A flat ``sample_sheet`` can be mapped over a
``paired_or_unpaired`` input via ``single_datasets`` sub-collection mapping,
and ``sample_sheet:paired`` can be mapped over ``paired_or_unpaired`` just as
``list:paired`` can.


(SAMPLE_SHEET_MAPPING_OVER_PAIRED_OR_UNPAIRED)=
(SAMPLE_SHEET_PAIRED_MAPPING_OVER_PAIRED_OR_UNPAIRED)=
(SAMPLE_SHEET_PAIRED_OR_UNPAIRED_MATCHES_LIST_PAIRED_OR_UNPAIRED)=
<details><summary>Examples</summary>

:::{admonition} Example: `SAMPLE_SHEET_MAPPING_OVER_PAIRED_OR_UNPAIRED` 
:class: note

Assuming,

* $ d_1,...,d_n $ are datasets
* $ tool \text{ is } (i: \text{ collection<paired\_or\_unpaired> }) \Rightarrow \{ o: \text{ dataset } \} $
* $ C $ is $ \text{CollectionInstance<}\text{sample\_sheet},\left\{ \text{ i1 }=d_1, ..., \text{ in }=d_n \right\}\text{>} $
* $ C_AS_UNPAIRED_i = CollectionInstance<\text{paired\_or\_unpaired},\left\{\text{unpaired}=di\right\}> for i from 1...n $


then

$$tool(i=\text{mapOver}(C, '\text{single\_datasets}')) \mapsto \left\{o: \text{collection}<\text{sample\_sheet},\left\{\text{i1}=tool(i=C_AS_UNPAIRED_1)[o],...,\text{in}=tool(i=C_AS_UNPAIRED_n)[o]\right\}>\right\}$$

:::



:::{admonition} Example: `SAMPLE_SHEET_PAIRED_MAPPING_OVER_PAIRED_OR_UNPAIRED` 
:class: note

Assuming,

* $ d_f $, $ d_r $ are datasets
* $ tool \text{ is } (i: \text{ collection<paired\_or\_unpaired> }) \Rightarrow \{ o: \text{ dataset } \} $
* $ C $ is $ \text{CollectionInstance<}\text{sample\_sheet}:\text{paired},\left\{ \text{ el1 }=\left\{ \text{ forward }=d_f, \text{ reverse }=d_r \right\} \right\}\text{>} $
* $ C_AS_MIXED $ is $ \text{CollectionInstance<}\text{sample\_sheet}:\text{paired\_or\_unpaired},\left\{ \text{ el1 }=\left\{ \text{ forward }=d_f, \text{ reverse }=d_r \right\} \right\}\text{>} $


then

$$tool(i=\text{mapOver}(C)) == tool(i=\text{mapOver}(C_AS_MIXED))$$

:::



:::{admonition} Example: `SAMPLE_SHEET_PAIRED_OR_UNPAIRED_MATCHES_LIST_PAIRED_OR_UNPAIRED` 
:class: note

Assuming,

* $ d_f $, $ d_r $ are datasets
* $ tool \text{ is } (i: \text{ collection<list:paired\_or\_unpaired> }) \Rightarrow \{ o: \text{ dataset } \} $
* $ C $ is $ \text{CollectionInstance<}\text{sample\_sheet}:\text{paired\_or\_unpaired},\left\{ \text{ el1 }=\left\{ \text{ forward }=d_f, \text{ reverse }=d_r \right\} \right\}\text{>} $


then

$$tool(i=C) \rightarrow \left\{o: \text{dataset}\right\}$$

:::



</details><br>



The type matching is asymmetric: a ``sample_sheet`` output can satisfy a ``list``
input because sample sheets carry all the structural information lists have (plus
metadata). However, a ``list`` output cannot satisfy a ``sample_sheet`` input because
lists lack the ``column_definitions`` and per-element ``columns`` metadata that
sample sheet consumers expect.


(LIST_NOT_MATCHES_SAMPLE_SHEET)=
(LIST_PAIRED_NOT_MATCHES_SAMPLE_SHEET_PAIRED)=
(SAMPLE_SHEET_MATCHES_SAMPLE_SHEET)=
<details><summary>Examples</summary>

:::{admonition} Example: `LIST_NOT_MATCHES_SAMPLE_SHEET` 
:class: note

Assuming,

* $ d_1,...,d_n $ are datasets
* $ tool \text{ is } (i: \text{ collection<sample\_sheet> }) \Rightarrow \{ o: \text{ dataset } \} $
* $ C $ is $ \text{CollectionInstance<}\text{list},\left\{ \text{ i1 }=d_1, ..., \text{ in }=d_n \right\}\text{>} $


then

$$tool(i=C)\text{ is invalid}$$

:::



:::{admonition} Example: `LIST_PAIRED_NOT_MATCHES_SAMPLE_SHEET_PAIRED` 
:class: note

Assuming,

* $ d_f $, $ d_r $ are datasets
* $ tool \text{ is } (i: \text{ collection<sample\_sheet:paired> }) \Rightarrow \{ o: \text{ dataset } \} $
* $ C $ is $ \text{CollectionInstance<}\text{list}:\text{paired},\left\{ \text{ el1 }=\left\{ \text{ forward }=d_f, \text{ reverse }=d_r \right\} \right\}\text{>} $


then

$$tool(i=C)\text{ is invalid}$$

:::



:::{admonition} Example: `SAMPLE_SHEET_MATCHES_SAMPLE_SHEET` 
:class: note

Assuming,

* $ d_1,...,d_n $ are datasets
* $ tool \text{ is } (i: \text{ collection<sample\_sheet> }) \Rightarrow \{ o: \text{ dataset } \} $
* $ C $ is $ \text{CollectionInstance<}\text{sample\_sheet},\left\{ \text{ i1 }=d_1, ..., \text{ in }=d_n \right\}\text{>} $


then

$$tool(i=C) \rightarrow \left\{o: \text{dataset}\right\}$$

:::



</details><br>



## Mapping Axes

This section is for implementers. It describes how the backend turns the collections mapped
over a tool or workflow step into executions and implicit collections. The implementation is
``MappingPlan`` in `lib/galaxy/model/dataset_collections/mapping_axes.py`.

### Axes

A *mapping axis* is one independent dimension of a map-over. Linked inputs advance together, so
they all share one axis. An unlinked input is combined with every element of the others, so it
has an axis of its own. The executions are nested loops over the axes. Unlinked axes come first,
ordered by input name, and the linked axis is last, so it varies fastest.

| Inputs mapped over a dataset input | Axes | Executions | Implicit collections |
|---|---|---|---|
| linked `list` of 3 and `list` of 3 | 1 | 3 | `list` |
| unlinked `list` of 2, linked `list` of 3 | 2 | 6 | `list:list` |
| `list:paired` of 2 pairs | 1 | 4 | `list:paired` |

The last row has one axis because its levels are not independent: each pair has its own datasets.
The number of levels is the *rank* of the axis, 2 here. A *coordinate* on the axis has one index
per level, so `(1, 0)` is the first dataset of the second pair.

### Implicit collections

An execution is identified by one coordinate per axis. Joined together, they are the position of
its outputs in the implicit collections, whose structure is every axis nested in the ones before
it. Outputs are placed by counting, so jobs have to be created in the order of those positions.
An axis without elements leaves no executions, and gives empty implicit collections.

### Conditional steps

A conditional step evaluates its `when` expression once per execution, and skips the executions
where it is false. Skipped executions keep their place in the implicit collections.

If the step is a subworkflow, each step inside takes the value of the subworkflow execution it
belongs to. The start of a coordinate says which one that is. If a subworkflow is mapped over a
`list` and a step inside goes on to map over a `list:list` with the same outer elements, the
step's executions `(1, 0)` and `(1, 1)` both belong to subworkflow execution `(1)`.

Every execution of the step belongs to exactly one subworkflow execution, also if the step maps
over an unrelated collection or consumes a whole inner list, because a step inside a subworkflow
runs in each of the subworkflow's executions (see "Callable workflow boundaries").


## Callable workflow boundaries

A subworkflow is a callable step. Mapping the call establishes ordered mapping
axes for the whole child workflow; it does not clone the child invocation once
per input element. **One child invocation is the permanent execution model.**
The jobs scheduled inside that invocation carry element cardinality and provenance.
Additional child invocation rows are not a future completion criterion for mapping.

The axes are the ones described in "Mapping Axes". An axis also has an identity, which lets
downstream steps recognize a coordinate inherited from the callable rather than map over it
again. An input binding records which axis coordinates select the input's elements; a step can
inherit an axis without binding any input to it.

Every executable child step inherits the call's axes, including a step with no data
dependency on the input that caused the call to map. A local child mapping axis is
appended after inherited axes and forms a Cartesian product. Linked inputs on the
same axis remain zipped. The declared child input type does not change: a direct
``list`` input is still a ``list`` even when child outputs gain an outer ``list``.

### Worked examples

Let the parent map a child call over ``A = [X, Y]`` and pass a direct collection
``B = [P, Q, R]`` to another child input.

- A child step consuming the mapped dataset runs 2 jobs and produces ``list[A]``
  ([framework assertions](https://github.com/galaxyproject/galaxy/blob/dev/lib/galaxy_test/workflow/subworkflow_mapping_per_step.gxwf-tests.yml),
  [API cardinality test](https://github.com/galaxyproject/galaxy/blob/dev/lib/galaxy_test/api/test_workflows.py),
  ``test_subworkflow_mapping_callable_boundary_job_cardinality``).
- A child step mapping over ``B`` runs 6 jobs and produces ``list[A]:list[B]`` in
  stable ``A``-then-``B`` order (the same framework and API cardinality tests).
- A child step consuming both inputs has the same 6-coordinate product (the same
  framework and API cardinality tests, plus mapping plan unit
  ``test_nested_plan_runs_in_every_outer_execution``).
- A child step that maps over a list with other elements than ``A`` follows the same rule, whatever
  the lengths: its jobs for ``Y`` are skipped if the call is conditional and false for ``Y`` (unit
  ``test_unrelated_list_is_mapped_over_in_every_subworkflow_execution``).
- A child step that consumes ``B`` whole, for example with a ``multiple="true"`` data parameter, runs
  2 jobs that each get all of ``B``
  ([framework assertions](https://github.com/galaxyproject/galaxy/blob/dev/lib/galaxy_test/workflow/subworkflow_map_over_whole_collections.gxwf-tests.yml)).
- If the call is mapped over a ``list:paired`` for a child input that takes a ``paired``, each coordinate
  has one pair, and passing that input on to another subworkflow passes that pair (the same framework
  assertions).
- A child step that consumes a whole inner list, when the call is mapped over the datasets of that
  nested list, still runs once per dataset, with the ``when`` value of that dataset. Its jobs for
  the datasets of one inner list get the same input (unit
  ``test_step_consuming_an_inner_list_runs_for_every_subworkflow_execution``).
- A child output wired directly to ``B`` runs no producer jobs, but is shaped as
  ``list[A]:list[B]``. Each ``A`` element owns a distinct child collection while
  both children share the original HDAs (the framework assertions and API
  cardinality test above).
- A child output wired directly to the mapped dataset reuses the existing
  ``list[A]`` object when it already covers the complete axis path (the framework
  assertions and API cardinality test above; refined partial paths are pinned by
  unit ``test_partial_refined_axis_passthrough_is_broadcast_over_missing_suffix``).
- An empty ``A`` schedules no child jobs and still produces correctly typed empty
  outputs ([second framework case](https://github.com/galaxyproject/galaxy/blob/dev/lib/galaxy_test/workflow/subworkflow_mapping_per_step.gxwf-tests.yml)).
  A false conditional coordinate is represented by skipped ``expression.json``
  leaves rather than leaking the input value (API
  ``test_run_workflow_conditional_subworkflow_step_map_over_expression_tool``).

At another nested callable boundary, inherited axes compose once in the same order;
they are not rediscovered or duplicated
([nested framework assertions](https://github.com/galaxyproject/galaxy/blob/dev/lib/galaxy_test/workflow/subworkflow_mapping_nested_passthrough.gxwf-tests.yml)).
Scheduler recovery reconstructs these axis identities before downstream steps are
considered (integration
``test_subworkflow_mapping_axes_survive_scheduling_rounds``).

### Pass-through and representation boundaries

Dataset and collection pass-through outputs are supported. Materialized collection
wrappers preserve identifiers, order, collection type, and sample-sheet column/row
metadata. They are new structural objects, so collection-association tags are not
part of this guarantee; leaf HDAs (and their dataset metadata/tags) are shared.

Mapped parameter/``output_value`` pass-through is intentionally unsupported because
there is no dataset collection model object in which to persist the mapped values.
It requires a separate public type and persistence design (unit
``test_mapped_parameter_passthrough_is_explicitly_unsupported`` in
[workflow module tests](https://github.com/galaxyproject/galaxy/blob/dev/test/unit/workflows/test_modules.py)).

One currently rejected topology is a branch-dependent declared suffix discovered
after more than one already-independent inherited axis—for example independent
``A × B`` axes where only some branches reveal an additional ``C`` suffix. Encoding
that faithfully requires collapsing the Cartesian prefix into a dependent tree.
Galaxy rejects this shape rather than silently under-slicing or inventing duplicate
jobs (unit ``test_direct_linked_peer_deeper_than_embedded_component_is_rejected``
in the workflow module tests above).

### Executable specification

The contract is pinned across layers:

- [workflow-editor terminal tests](https://github.com/galaxyproject/galaxy/blob/dev/client/src/components/Workflow/Editor/modules/terminals.test.ts)
  cover representative callable input/output signatures and connection order;
- [framework fixtures](https://github.com/galaxyproject/galaxy/blob/dev/lib/galaxy_test/workflow/subworkflow_mapping_per_step.gxwf.yml)
  and their [assertions](https://github.com/galaxyproject/galaxy/blob/dev/lib/galaxy_test/workflow/subworkflow_mapping_per_step.gxwf-tests.yml)
  cover inherited/local products, empty axes, and pass-throughs;
- [nested pass-through fixture](https://github.com/galaxyproject/galaxy/blob/dev/lib/galaxy_test/workflow/subworkflow_mapping_nested_passthrough.gxwf.yml)
  covers composition across two callable boundaries;
- [API assertions](https://github.com/galaxyproject/galaxy/blob/dev/lib/galaxy_test/api/test_workflows.py)
  pin one child invocation, job cardinality, conditional skips, output shape, and
  object ownership;
- [mapping plan tests](https://github.com/galaxyproject/galaxy/blob/dev/test/unit/data/dataset_collections/test_mapping_axes.py)
  pin ordered products, linked zip behavior, refined axes, conditions, and empties;
- [map-over planner tests](https://github.com/galaxyproject/galaxy/blob/dev/test/unit/workflows/test_map_over.py)
  pin the ``when`` value of each execution of a step inside a mapped call;
- [scheduler recovery test](https://github.com/galaxyproject/galaxy/blob/dev/test/integration/test_workflow_scheduling_options.py)
  pins persistence across scheduling rounds.


## Type Compatibility Algebra

This section is for implementers. It describes the three operations that
answer "do these collection types fit together?" — used at workflow
editor connection time and at runtime when sibling inputs are matched
under a common map-over.

### The lattice

The base types form a small subtype lattice:

```
list                paired_or_unpaired
 |                    |
sample_sheet         paired
```

Edges are subtype relations. A `sample_sheet` value carries column
metadata that a `list` does not, so it can be substituted where a
`list` is required (information is preserved); the reverse is not safe.
A `paired` value always has two elements; `paired_or_unpaired` admits
1 or 2, so a `paired` can be substituted where `paired_or_unpaired` is
required, but not the reverse.

Nesting composes. `list:paired_or_unpaired` is a supertype of both
`list:paired` and `list` (the latter via the "single-dataset wrapped
as unpaired" interpretation), so it has two incomparable subtypes.

### Three operations

| Operation | Symmetry | Question | Used at |
|---|---|---|---|
| `accepts(other)` | Asymmetric | Does an input slot of type `self` accept an output of type `other`? | Workflow-editor edge validation |
| `compatible(other)` | Symmetric | Do `self` and `other` match such that they could drive a common map-over over sibling inputs of one tool? | Sibling-matching: matching sibling HDCAs / sibling map-over states under a common mapping |
| `can_map_over(other)` | Asymmetric | Does `self` have proper subcollections of type `other` — i.e. can `self` be mapped over to feed an `other` slot? | Connection-time map-over decisions; runtime `effective_collection_type` arithmetic |

Conventions: `input_type.accepts(output_type)` for direct edges;
`output_type.can_map_over(input_type)` for map-over. `accepts` and
`can_map_over` differ in that `accepts` is the direct-edge case
where ranks already align, while `can_map_over` is the strict nesting
case where the output has *more* rank than the input. `compatible`
is symmetric and either side may go first.

`compatible(a, b)` is implemented as `a.accepts(b) or b.accepts(a)`.

### Where each is used

- `accepts` is called at single-edge validation: connecting one output
  to one input. The asymmetry between input and output sides matters
  here. Examples: `connection_types.can_match`,
  `query.HistoryQuery.direct_match`, and the workflow-editor input
  attachment paths in `terminals.ts`.

- `compatible` is called when two collections must drive a common
  map-over as siblings. Neither side is the input slot; both are
  concrete shapes (observed HDCA shapes at runtime, sibling map-over
  states at connection time). Order of arrival must not change the
  answer. Examples: Python `Tree.compatible_shape` (matching.py,
  execute.py) and the `mappingConstraints` checks in `terminals.ts`.

- `can_map_over` is called when deciding whether an output of higher
  rank can drive a map-over into a lower-rank input — for instance, a
  `list:paired` output feeding a `paired` input by iterating the outer
  list. The Python and TypeScript names match
  (`can_map_over` / `canMapOver`) because it is the same operational
  question in both layers.

Routing a sibling-matching question through `accepts` instead of
`compatible` produces order-dependent behavior — which sibling input
arrived first changes whether the workflow validates. This was a real
bug in earlier revisions of both the Python and TypeScript code.

### Worked examples

- `paired.accepts(paired_or_unpaired)` is `False`. A 1-element
  paired_or_unpaired output cannot be connected to an input slot
  that strictly requires a pair. Test: `test_paired_accepts_relation`.

- `paired.compatible(paired_or_unpaired)` is `True`. If both observed
  sibling collections happen to align in cardinality, they match for
  sibling iteration; cardinality checking happens later at the
  children level. Test:
  `test_paired_and_paired_or_unpaired_match_symmetric`.

- `sample_sheet.accepts(list)` is `False`; `list.accepts(sample_sheet)`
  is `True`. Tests:
  `test_sample_sheet_accepts_relation`, workflow editor
  `"rejects list -> sample_sheet connection (asymmetry)"`.

- `sample_sheet.compatible(list)` and `list.compatible(sample_sheet)`
  are both `True`. Tests: `test_compatible`,
  `test_tree_compatible_shape_sample_sheet_list_symmetric`.

### Cross-language synchronization

The Python implementation lives in
`lib/galaxy/model/dataset_collections/type_description.py`. The
TypeScript implementation lives in
`client/src/components/Workflow/Editor/modules/collectionTypeDescription.ts`.
Both must stay in sync; method names and conventions are identical.


