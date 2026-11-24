// srcdoc and data: URLs carry the embedded document itself on its parent element.
// Keep the parent's class, id and network src for the ordinary wall detector.
function frameAttributes(pairs, source, base, intern) {
  const retained = [];
  for (let i = 0; i < pairs.length; i += 2) {
    const key = source[pairs[i]];
    const url = key === 'src' ? URL.parse(source[pairs[i + 1]], base) : null;
    if (key === 'class' || key === 'id' || url?.protocol === 'http:' || url?.protocol === 'https:') {
      retained.push(intern(pairs[i]), intern(pairs[i + 1]));
    }
  }
  return retained;
}

// DOMSnapshot interns strings across *all* documents. Build the wire snapshot from
// the columns hearth.engine.snapshot decodes, interning only strings those columns use.
// New CDP fields therefore stay in Chrome until the reader explicitly needs them.
export function projectMainDocument(doc, source, hasChildren) {
  const strings = [];
  const indices = new Map();
  function intern(index) {
    if (index === -1) return -1; // CDP's absent string.
    if (!indices.has(index)) {
      if (!Number.isInteger(index) || typeof source[index] !== 'string') {
        throw Error('Invalid snapshot string index');
      }
      indices.set(index, strings.length);
      strings.push(source[index]);
    }
    return indices.get(index);
  }

  const {nodes, layout} = doc;
  const owners = new Set(nodes.contentDocumentIndex?.index);
  const base = source[doc.baseURL] ?? source[doc.documentURL];
  const attributes = nodes.attributes.map((pairs, i) => {
    // XHTML can use a namespace prefix on the frame element.
    if (owners.has(i) || /(^|:)i?frame$/i.test(source[nodes.nodeName[i]])) {
      owners.add(i); // A blocked or out-of-process frame may have no child in this snapshot.
      return frameAttributes(pairs, source, base, intern);
    }
    return pairs.map(intern);
  });

  // The shared decoder uses node bounds and styles, not inline glyph offsets or
  // the layout text column used to settle the page. Neither belongs on the wire.
  const root = {
    documentURL: intern(doc.documentURL), title: intern(doc.title),
    contentWidth: doc.contentWidth, contentHeight: doc.contentHeight,
    nodes: {
      parentIndex: nodes.parentIndex, nodeType: nodes.nodeType, backendNodeId: nodes.backendNodeId,
      nodeName: nodes.nodeName.map(intern), nodeValue: nodes.nodeValue.map(intern), attributes,
      shadowRootType: nodes.shadowRootType && {
        index: nodes.shadowRootType.index, value: nodes.shadowRootType.value.map(intern),
      },
      inputChecked: nodes.inputChecked && {index: nodes.inputChecked.index},
    },
    layout: {nodeIndex: layout.nodeIndex, bounds: layout.bounds,
      styles: layout.styles.map(row => row.map(intern))},
  };
  return {snapshot: {documents: [root], strings}, frames_omitted: hasChildren || owners.size > 0};
}
