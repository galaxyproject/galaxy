import { isDefined, isValidNumber } from "@/utils/validation";

/** Find a data/data_collection parameter in a tool form ``inputs`` tree by
 * its full ``|``-separated dotted name. Reuses ``visitInputs`` (which already
 * encodes Galaxy's path conventions: ``|`` for conditionals/sections and
 * ``_${i}`` for repeat iterations) so the lookup matches the server-side
 * ``populate_model.py`` path construction.
 *
 * @param{Array}  inputs       - Tool form inputs tree (e.g. formConfig.inputs).
 * @param{String} targetName   - Full dotted name to find.
 * @returns the matching parameter node, or ``null`` if not found.
 */
export function findInputByDottedName(inputs, targetName) {
    return findInputPathByDottedName(inputs, targetName)?.node ?? null;
}

/** @typedef {import("./composables/useFormState").FormInputNode} FormInputNode */
/** A section, conditional or repeat block (``index`` set) enclosing an input, as ``visitInputs`` passes it.
 * @typedef {{ node: FormInputNode, index?: number }} EnclosingInput
 */

/** Like ``findInputByDottedName``, but also returns the enclosing containers
 * as ``visitInputs`` passes them.
 * @returns {{ node: FormInputNode, parents: EnclosingInput[] } | null}
 */
export function findInputPathByDottedName(inputs, targetName) {
    let found = null;
    visitInputs(inputs, (node, name, _context, parents) => {
        if (!found && name === targetName && (node.type === "data" || node.type === "data_collection")) {
            found = { node, parents };
        }
    });
    return found;
}

/** Title of a repeat block, as shown in the form, for a 0-based index. */
export function repeatTitle(index, title) {
    return `${index + 1}: ${title}`;
}

/** Visits tool inputs.
 * @param{dict}   inputs    - Nested dictionary of input elements
 * @param{dict}   callback  - Called with the model node, its full name, sibling context and enclosing
 *                            containers (outermost first; ``{ node, index }`` with ``index`` set for repeat blocks)
 */
export function visitInputs(inputs, callback, prefix = "", context = undefined, parents = []) {
    context = Object.assign({}, context);
    for (const key in inputs) {
        const input = inputs[key];
        if (input && input.type && input.name) {
            context[input.name] = input;
        }
    }
    for (var key in inputs) {
        var node = inputs[key];
        node.name = node.name || key;
        var name = prefix ? `${prefix}|${node.name}` : node.name;
        switch (node.type) {
            case "repeat":
                if (node.cache) {
                    for (const [j, cache] of Object.entries(node.cache)) {
                        visitInputs(cache, callback, `${name}_${j}`, context, [...parents, { node, index: Number(j) }]);
                    }
                }
                break;
            case "conditional":
                if (node.test_param) {
                    callback(node.test_param, `${name}|${node.test_param.name}`, context, parents);
                    var selectedCase = matchCase(node, node.test_param.value);
                    if (selectedCase != -1) {
                        visitInputs(node.cases[selectedCase].inputs, callback, name, context, [...parents, { node }]);
                    } else {
                        console.debug(`Form.utilities::visitInputs() - Invalid case for ${name}.`);
                    }
                } else {
                    console.debug(`Form.utilities::visitInputs() - Conditional test parameter missing for ${name}.`);
                }
                break;
            case "section":
                visitInputs(node.inputs, callback, name, context, [...parents, { node }]);
                break;
            default:
                callback(node, name, context, parents);
        }
    }
}

/** Visits ALL inputs including every conditional case (not just the active one).
 * Used for syncing server attributes to all conditional branches.
 * @param{Array}    inputs    - Nested array of input elements
 * @param{Function} callback  - Called with each input node and its name
 * @param{String}   prefix    - Key prefix for nested param name construction
 */
export function visitAllInputs(inputs, callback, prefix = "") {
    for (var key in inputs) {
        var node = inputs[key];
        var nodeName = node.name || key;
        var name = prefix ? `${prefix}|${nodeName}` : nodeName;
        switch (node.type) {
            case "repeat":
                if (node.cache) {
                    for (const [j, cache] of Object.entries(node.cache)) {
                        visitAllInputs(cache, callback, `${name}_${j}`);
                    }
                }
                break;
            case "conditional":
                if (node.test_param) {
                    callback(node.test_param, `${name}|${node.test_param.name}`);
                    for (var i = 0; i < node.cases.length; i++) {
                        visitAllInputs(node.cases[i].inputs, callback, name);
                    }
                }
                break;
            case "section":
                visitAllInputs(node.inputs, callback, name);
                break;
            default:
                callback(node, name);
        }
    }
}

/** Matches conditional values to selected cases.
 * @param{dict}   input     - Definition of conditional input parameter
 * @param{dict}   value     - Current value
 */
export function matchCase(input, value) {
    if (input.test_param.type == "boolean") {
        if (["true", true].includes(value)) {
            if (input.test_param.truevalue !== undefined) {
                value = input.test_param.truevalue;
            } else {
                value = "true";
            }
        } else {
            if (input.test_param.falsevalue !== undefined) {
                value = input.test_param.falsevalue;
            } else {
                value = "false";
            }
        }
    }
    for (let i = 0; i < input.cases.length; i++) {
        if (input.cases[i].value == value) {
            return i;
        }
    }
    return -1;
}

/** Collect the warnings the server attached to top-level inputs, keyed by input name, for FormDisplay's warnings prop.
 * FormDisplay resets each input's own warning field when it clones the inputs.
 * @param{Array}  inputs  - Input elements as sent by the server
 * @returns{dict|null} Warnings by input name, or null when there are none
 */
export function inputWarnings(inputs) {
    const warnings = {};
    for (const input of inputs || []) {
        if (input.warning) {
            warnings[String(input.name)] = input.warning;
        }
    }
    return Object.keys(warnings).length > 0 ? warnings : null;
}

/** Match server validation response to highlight inputs
 * @param{dict}   index     - Index of input elements
 * @param{dict}   response  - Nested dictionary with error/warning messages
 */
export function matchInputs(index, response) {
    var result = {};
    function search(id, head) {
        if (typeof head === "string") {
            if (index[id]) {
                result[id] = head;
            }
        } else {
            for (var i in head) {
                var new_id = i;
                if (id !== "") {
                    var separator = "|";
                    if (head instanceof Array) {
                        separator = "_";
                    }
                    new_id = id + separator + new_id;
                }
                search(new_id, head[i]);
            }
        }
    }
    search("", response);
    return result;
}

/** Builds a nested state dict from the form input tree and flat formData.
 * Produces the format expected by RequestToolState (POST /api/jobs).
 * @param{Array}    inputs    - Nested array of input elements (the tool form tree)
 * @param{Object}   formData  - Flat dictionary with pipe-separated keys (e.g. "cond|param")
 * @returns{Object} Nested dictionary matching the RequestToolState format
 */
export function buildNestedState(inputs, formData) {
    return _buildLevel(inputs, formData, "");
}

function _buildLevel(inputs, formData, prefix) {
    const result = {};
    for (const key in inputs) {
        const node = inputs[key];
        const nodeName = node.name || key;
        const flatKey = prefix ? `${prefix}|${nodeName}` : nodeName;
        switch (node.type) {
            case "repeat": {
                const items = [];
                if (node.cache) {
                    for (const [j, cache] of Object.entries(node.cache)) {
                        items.push(_buildLevel(cache, formData, `${flatKey}_${j}`));
                    }
                }
                result[nodeName] = items;
                break;
            }
            case "conditional": {
                const condResult = {};
                if (node.test_param) {
                    const testKey = `${flatKey}|${node.test_param.name}`;
                    const testValue = _convertValue(node.test_param, formData[testKey]);
                    condResult[node.test_param.name] = testValue;
                    const selectedCase = matchCase(node, testValue ?? node.test_param.value);
                    if (selectedCase !== -1) {
                        Object.assign(condResult, _buildLevel(node.cases[selectedCase].inputs, formData, flatKey));
                    }
                }
                result[nodeName] = condResult;
                break;
            }
            case "section":
                result[nodeName] = _buildLevel(node.inputs, formData, flatKey);
                break;
            default:
                result[nodeName] = _convertValue(node, formData[flatKey]);
        }
    }
    return result;
}

function _convertValue(node, value) {
    if (node.type === "data" || node.type === "data_collection") {
        return _convertDataValue(value, node.multiple);
    }
    if (node.type === "data_column") {
        if (value === undefined) {
            return undefined;
        }
        if (value === null || value === "") {
            return null;
        }
        if (Array.isArray(value)) {
            return value.map((v) => (typeof v === "string" ? parseInt(v, 10) : v));
        }
        return typeof value === "string" ? parseInt(value, 10) : value;
    }
    if (node.type === "integer") {
        if (value === undefined) {
            return undefined;
        }
        if (value === null || value === "") {
            return null;
        }
        return typeof value === "string" ? parseInt(value, 10) : value;
    }
    if (node.type === "float") {
        if (value === undefined) {
            return undefined;
        }
        if (value === null || value === "") {
            return null;
        }
        return typeof value === "string" ? parseFloat(value) : value;
    }
    if (node.type === "boolean") {
        if (typeof value === "string") {
            return value === "true";
        }
        return value;
    }
    if (node.type === "select" && node.multiple) {
        if (value === null || value === undefined) {
            return value;
        }
        if (!Array.isArray(value)) {
            return [value];
        }
        return value;
    }
    return value;
}

function _convertDataValue(value, multiple = false) {
    if (!value || !value.values || value.values.length === 0) {
        return null;
    }
    if (value.batch) {
        return {
            __class__: "Batch",
            values: value.values.map((v) => _convertDataEntry(v)),
        };
    }
    if (value.values.length === 1 && !multiple) {
        return _convertDataEntry(value.values[0]);
    }
    return value.values.map((v) => _convertDataEntry(v));
}

function _convertDataEntry(v) {
    const entry = { src: v.src, id: v.id };
    if (v.map_over_type) {
        entry.map_over_type = v.map_over_type;
    }
    return entry;
}

/** Validate value against a regular expression pattern
 * @param{object} validator - Validator definition
 * @param{*}      value     - Value to validate
 * @returns{object} Object with isValid boolean and message string
 */
function validateRegex(validator, value) {
    try {
        const regex = new RegExp(validator.expression);
        const matches = regex.test(String(value));
        const isValid = validator.negate ? !matches : matches;
        return {
            isValid: isValid,
            message: isValid ? null : validator.message,
        };
    } catch (error) {
        return {
            isValid: false,
            message: `Invalid validation pattern: ${error.message}`,
        };
    }
}

/** Validate value length is within specified bounds
 * @param{object} validator - Validator definition
 * @param{*}      value     - Value to validate
 * @returns{object} Object with isValid boolean and message string
 */
function validateLength(validator, value) {
    const valueLength = String(value).length;
    let isValid = true;

    if (isValidNumber(validator.min) && valueLength < validator.min) {
        isValid = false;
    }
    if (isValidNumber(validator.max) && valueLength > validator.max) {
        isValid = false;
    }
    if (validator.negate) {
        isValid = !isValid;
    }

    return {
        isValid: isValid,
        message: isValid ? null : validator.message,
    };
}

/** Validate numeric value is within specified range
 * @param{object} validator - Validator definition
 * @param{*}      value     - Value to validate
 * @returns{object} Object with isValid boolean and message string
 */
function validateInRange(validator, value) {
    const numericValue = Number(value);

    if (isNaN(numericValue)) {
        return {
            isValid: false,
            message: "Value must be numeric for range validation",
        };
    }

    let isValid = true;

    if (isValidNumber(validator.min) && numericValue < validator.min) {
        isValid = false;
    }
    if (isValidNumber(validator.max) && numericValue > validator.max) {
        isValid = false;
    }
    if (validator.negate) {
        isValid = !isValid;
    }

    return {
        isValid: isValid,
        message: isValid ? null : validator.message,
    };
}

// Map validator types to their validation functions
const validatorFunctions = {
    regex: validateRegex,
    length: validateLength,
    in_range: validateInRange,
};

/** Run a single validator
 * @param{object} validator - Validator definition with type, expression, message, etc.
 * @param{*}      value     - Value to validate
 * @returns{object} Object with isValid boolean and message string
 */
function runValidator(validator, value) {
    const validatorFunc = validatorFunctions[validator.type];
    if (validatorFunc) {
        return validatorFunc(validator, value);
    }
    // Unknown validator type - consider valid by default
    return { isValid: true, message: null };
}

/** Whether a select input defaults to an empty string option
 * @param{object} inputDef - Input definition; select options are [label, value, selected] tuples
 */
function defaultsToEmptyOption(inputDef) {
    return inputDef.type == "select" && (inputDef.options ?? []).some((option) => option[1] === "" && option[2]);
}

/** Validates input parameters to identify issues before submitting a server request, where comprehensive validation is performed.
 * @param{dict}   index     - Index of input elements
 * @param{dict}   values    - Dictionary of parameter values
 */
export function validateInputs(index, values, rejectEmptyRequiredInputs = false) {
    let batchN = -1;
    let batchSrc = null;
    for (const inputId in index) {
        const inputDef = index[inputId];
        const inputValue = values[inputId];
        const isEmpty = !isDefined(inputValue) || inputValue === "";
        const hasValue = !isEmpty;
        // A default file fills an empty data input on the server.
        const isRequired = !inputDef.optional && !inputDef.default_location;
        if (!inputDef || inputDef.step_linked) {
            continue;
        }
        if (isRequired && inputDef.type != "hidden") {
            if (
                !isDefined(inputValue) ||
                (rejectEmptyRequiredInputs && inputValue === "" && !defaultsToEmptyOption(inputDef)) ||
                (Array.isArray(inputValue) && inputValue.length === 0)
            ) {
                return [inputId, "Please provide a value for this option."];
            }
        }
        if (inputDef.wp_linked && inputDef.text_value == inputValue) {
            return [inputId, "Please provide a value for this workflow parameter."];
        }
        if (inputValue && Array.isArray(inputValue.values) && inputValue.values.length == 0 && isRequired) {
            return [inputId, "Please provide data for this input."];
        }
        if (inputValue) {
            if (inputValue.rules && inputValue.rules.length == 0) {
                return [inputId, "No rules defined, define at least one rule."];
            }
            if (inputValue.mapping && inputValue.mapping.length == 0) {
                return [inputId, "No collection identifiers defined, specify at least one collection identifier."];
            }
            if (inputValue.rules && inputValue.rules.length > 0) {
                for (const rule of inputValue.rules) {
                    if (rule.error) {
                        return [inputId, "Error detected in one or more rules."];
                    }
                }
            }
        }
        if (inputValue && inputValue.batch) {
            const n = inputValue.values.length;
            const src = n > 0 && inputValue.values[0] && inputValue.values[0].src;
            if (src) {
                if (batchSrc === null) {
                    batchSrc = src;
                } else if (batchSrc !== src) {
                    return [inputId, "Please select either dataset or dataset list fields for all batch mode fields."];
                }
            }
            if (batchN === -1) {
                batchN = n;
            } else if (batchN !== n) {
                return [
                    inputId,
                    `Please make sure that you select the same number of inputs for all batch mode fields. This field contains ${n} selection(s) while a previous field contains ${batchN}.`,
                ];
            }
        }

        // Run custom validators if field is required or has a value
        if (inputDef.validators && (isRequired || hasValue)) {
            for (const validator of inputDef.validators) {
                const validationResult = runValidator(validator, inputValue);
                if (!validationResult.isValid) {
                    return [inputId, validationResult.message];
                }
            }
        }
    }
    return null;
}
