/* Classes for reasoning about collection map-over state and the
   compatibility algebra.

   Two operations on collection types:
   - accepts(other): asymmetric. input_type.accepts(output_type) is true
     iff an output of type other can be connected to an input slot of
     type this. Used at workflow-editor edge validation.
   - compatible(other): symmetric. True iff this and other match such
     that they could drive a common map-over over sibling inputs of one
     tool. Used for sibling map-over state checks (neither side is the
     input slot), e.g. mappingConstraints in terminals.ts.

   Mirrors the Python implementation in
   packages/data/src/galaxy/model/dataset_collections/type_description.py — keep in sync.
   See packages/data/src/galaxy/model/dataset_collections/types/collection_semantics.yml
   "Type Compatibility Algebra" for the lattice diagram and worked examples.

   Type variants:
   null: not a collection?
   NULL_COLLECTION_TYPE_DESCRIPTION: also not a collection. Is there any difference with null ?
   ANY_COLLECTION_TYPE_DESCRIPTION: collection, but will never be mapped over (input has no collection_type)
   CollectionTypeDescription: "normal" collection, with a `collection_type`
*/

export interface CollectionTypeDescriptor {
    isCollection: boolean;
    collectionType: string | null;
    rank: number;
    accepts(other: CollectionTypeDescriptor): boolean;
    compatible(other: CollectionTypeDescriptor): boolean;
    canMapOver(other: CollectionTypeDescriptor): boolean;
    append(other: CollectionTypeDescriptor): CollectionTypeDescriptor;
    equal(other: CollectionTypeDescriptor | null): boolean;
    toString(): string;
    effectiveMapOver(other: CollectionTypeDescriptor): CollectionTypeDescriptor;
}

export const NULL_COLLECTION_TYPE_DESCRIPTION: CollectionTypeDescriptor = {
    isCollection: false,
    collectionType: null,
    rank: 0,
    accepts: function (_other) {
        return false;
    },
    compatible: function (_other) {
        return false;
    },
    canMapOver: function () {
        return false;
    },
    toString: function () {
        return "NullCollectionType[]";
    },
    append: function (other) {
        return other;
    },
    equal: function (other) {
        return other === this;
    },
    effectiveMapOver: function (_other: CollectionTypeDescriptor) {
        return NULL_COLLECTION_TYPE_DESCRIPTION;
    },
};

export const ANY_COLLECTION_TYPE_DESCRIPTION: CollectionTypeDescriptor = {
    isCollection: true,
    collectionType: "any",
    rank: -1,
    accepts: function (other) {
        return NULL_COLLECTION_TYPE_DESCRIPTION !== other;
    },
    compatible: function (other) {
        return NULL_COLLECTION_TYPE_DESCRIPTION !== other;
    },
    canMapOver: function () {
        return false;
    },
    toString: function () {
        return "AnyCollectionType[]";
    },
    append: function () {
        return ANY_COLLECTION_TYPE_DESCRIPTION;
    },
    equal: function (other) {
        return other === this;
    },
    effectiveMapOver: function (_other: CollectionTypeDescriptor) {
        return NULL_COLLECTION_TYPE_DESCRIPTION;
    },
};

/**
 * Normalize collection type for comparison purposes.
 * sample_sheet behaves like list for mapping/matching.
 */
function normalizeCollectionType(collectionType: string): string {
    if (collectionType.startsWith("sample_sheet")) {
        return "list" + collectionType.slice("sample_sheet".length);
    }
    return collectionType;
}

export class CollectionTypeDescription implements CollectionTypeDescriptor {
    collectionType: string;
    isCollection: true;
    rank: number;

    constructor(collectionType: string) {
        this.collectionType = collectionType;
        this.isCollection = true;
        this.rank = collectionType.split(":").length;
    }
    append(other: CollectionTypeDescriptor): CollectionTypeDescriptor {
        if (other === NULL_COLLECTION_TYPE_DESCRIPTION) {
            return this;
        }
        if (other === ANY_COLLECTION_TYPE_DESCRIPTION) {
            return other;
        }
        return new CollectionTypeDescription(`${this.collectionType}:${other.collectionType}`);
    }
    /**
     * Asymmetric direct-edge check: does an input slot of type ``this``
     * accept an output of type ``other``? Convention:
     * ``input_type.accepts(output_type)``. Used at workflow-editor edge
     * validation.
     */
    accepts(other: CollectionTypeDescriptor) {
        const otherCollectionType = other.collectionType;
        if (other === NULL_COLLECTION_TYPE_DESCRIPTION) {
            return false;
        }
        if (other === ANY_COLLECTION_TYPE_DESCRIPTION) {
            return true;
        }
        // sample_sheet asymmetry: a sample_sheet input needs column metadata
        // that a plain-list output cannot provide. Check raw types before
        // normalization (which otherwise equates the two).
        if (
            this.collectionType.startsWith("sample_sheet") &&
            otherCollectionType &&
            !otherCollectionType.startsWith("sample_sheet")
        ) {
            return false;
        }
        const normalizedThis = normalizeCollectionType(this.collectionType);
        const normalizedOther = otherCollectionType ? normalizeCollectionType(otherCollectionType) : null;
        if (normalizedOther === "paired" && normalizedThis == "paired_or_unpaired") {
            return true;
        }
        if (normalizedThis.endsWith(":paired_or_unpaired")) {
            const asPlainList = normalizedThis.slice(0, -":paired_or_unpaired".length);
            if (normalizedOther === asPlainList) {
                return true;
            }
            const asPairedList = `${asPlainList}:paired`;
            if (normalizedOther === asPairedList) {
                return true;
            }
        }
        return normalizedOther == normalizedThis;
    }
    /**
     * Symmetric sibling-matching check: do ``this`` and ``other`` match
     * such that they could drive a common map-over over sibling inputs of
     * a single tool? Used for sibling map-over state checks
     * (terminals.ts mappingConstraints).
     */
    compatible(other: CollectionTypeDescriptor) {
        return this.accepts(other) || other.accepts(this);
    }
    canMapOver(other: CollectionTypeDescriptor) {
        if (!other.collectionType || other.collectionType === "any") {
            return false;
        }
        // sample_sheet asymmetry: a sample_sheet input requires sample_sheet
        // column metadata; a plain-list output cannot be mapped over it.
        // ``this`` is the output, ``other`` is the input.
        if (other.collectionType.startsWith("sample_sheet") && !this.collectionType.startsWith("sample_sheet")) {
            return false;
        }
        const normalizedThis = normalizeCollectionType(this.collectionType);
        const normalizedOther = normalizeCollectionType(other.collectionType);
        // Cannot map over self...
        if (normalizedThis == normalizedOther) {
            return false;
        }
        if (this._endsWith(normalizedThis, `:${normalizedOther}`)) {
            return true;
        }
        if (normalizedOther == "paired_or_unpaired") {
            // this can be thought of as a subcollection of anything except a pair
            // since it would match a pair exactly
            return normalizedThis != "paired";
        }
        if (normalizedOther.endsWith(":paired_or_unpaired")) {
            // e.g. list:list maps over list:paired_or_unpaired - strip :paired from this
            // (consumed by paired_or_unpaired) and require extra higher ranks that align
            const higherRanksRequired = normalizedOther.substring(0, normalizedOther.lastIndexOf(":"));
            const higherRanks = normalizedThis.endsWith(":paired")
                ? normalizedThis.substring(0, normalizedThis.lastIndexOf(":"))
                : normalizedThis;
            return this._endsWith(higherRanks, `:${higherRanksRequired}`);
        }
        return false;
    }
    effectiveMapOver(other: CollectionTypeDescriptor): CollectionTypeDescriptor {
        const thisCollectionType = this.collectionType;
        if (other.collectionType && this.canMapOver(other)) {
            const otherCollectionType = other.collectionType;
            const normalizedThis = normalizeCollectionType(thisCollectionType);
            const normalizedOther = normalizeCollectionType(otherCollectionType);
            // needs to be extended to include ending in :paired_or_unpaired.
            if (normalizedOther.endsWith("paired_or_unpaired")) {
                if (normalizedOther == "paired_or_unpaired") {
                    if (normalizedThis.endsWith("list")) {
                        // the elements of the inner most list are consumed by the
                        // paired_or_unpaired input.
                        return new CollectionTypeDescription(thisCollectionType);
                    }
                    return new CollectionTypeDescription(
                        thisCollectionType.substring(0, thisCollectionType.lastIndexOf(":")),
                    );
                } else if (normalizedThis.endsWith(":paired") || normalizedThis.endsWith(":list")) {
                    // otherCollectionType endswith :paired_or_unpaired
                    let currentCollectionType = thisCollectionType;
                    let currentOther = otherCollectionType;
                    while (currentOther.lastIndexOf(":") !== -1) {
                        currentOther = currentOther.substring(0, currentOther.lastIndexOf(":"));
                        currentCollectionType = currentCollectionType.substring(
                            0,
                            currentCollectionType.lastIndexOf(":"),
                        );
                    }
                    // and strip the last rank off for the remaining currentOther if
                    // the paired_or_unpaired consumed the inner paired collection
                    if (normalizedThis.endsWith(":paired")) {
                        currentCollectionType = currentCollectionType.substring(
                            0,
                            currentCollectionType.lastIndexOf(":"),
                        );
                    } else {
                        // this was a list so paired_or_unpaired will consume the datasets of the
                        // inner list and we can just stop here.
                    }
                    return new CollectionTypeDescription(currentCollectionType);
                }
            }
            const effectiveCollectionType = thisCollectionType.substring(
                0,
                thisCollectionType.length - otherCollectionType.length - 1,
            );
            return new CollectionTypeDescription(effectiveCollectionType);
        }
        return NULL_COLLECTION_TYPE_DESCRIPTION;
    }
    /** Literal type this collection is split into when mapped over an input of `subcollectionType`, like the server */
    splitCollectionType(subcollectionType: string): string {
        const collectionType = this.collectionType;
        if (collectionType.endsWith(`:${subcollectionType}`)) {
            return subcollectionType;
        }
        if (subcollectionType === "paired_or_unpaired") {
            return collectionType.endsWith("paired") ? "paired" : "single_datasets";
        }
        if (subcollectionType.endsWith(":paired_or_unpaired")) {
            // X:paired_or_unpaired consumes X and X:paired
            const asPlain = subcollectionType.slice(0, -":paired_or_unpaired".length);
            return collectionType.endsWith(`:${asPlain}:paired`) ? `${asPlain}:paired` : asPlain;
        }
        return subcollectionType;
    }
    equal(other: CollectionTypeDescriptor | null) {
        if (!other) {
            return false;
        }
        return other.collectionType == this.collectionType;
    }
    toString() {
        return `CollectionType[${this.collectionType}]`;
    }
    _endsWith(str: string, suffix: string) {
        return str.indexOf(suffix, str.length - suffix.length) !== -1;
    }
}

const collectionTypeRegex =
    /^((list|paired|paired_or_unpaired|record)(:(list|paired|paired_or_unpaired|record))*|sample_sheet|sample_sheet:paired|sample_sheet:record|sample_sheet:paired_or_unpaired)$/;

export function isValidCollectionTypeStr(collectionType: string | undefined) {
    if (collectionType) {
        return collectionTypeRegex.test(collectionType);
    } else {
        return true;
    }
}
