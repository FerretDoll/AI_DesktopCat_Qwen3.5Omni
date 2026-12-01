// Read the indexed triangles produced by scripts/export_twin.py. The renderer
// also uses the expanded positions for selecting joints with the pointer.
const components = {
    5121: Uint8Array,
    5123: Uint16Array,
    5125: Uint32Array,
    5126: Float32Array,
};
const joints = {body: null, yaw: 2, pitch: 2, left: 0, right: 1};

export async function loadPrintedParts() {
    const response = await fetch(new URL('./printed.glb', import.meta.url));
    if (!response.ok) throw new Error('未能读取打印件模型');
    const buffer = await response.arrayBuffer();
    const view = new DataView(buffer);
    if (view.getUint32(0, true) !== 0x46546c67 || view.getUint32(4, true) !== 2) {
        throw new Error('打印件模型文件无效');
    }
    const jsonLength = view.getUint32(12, true);
    const gltf = JSON.parse(new TextDecoder().decode(new Uint8Array(buffer, 20, jsonLength)));
    const binaryStart = 20 + jsonLength + 8;

    function attribute(index, width) {
        const accessor = gltf.accessors[index];
        const storage = gltf.bufferViews[accessor.bufferView];
        const ArrayType = components[accessor.componentType];
        const bytes = width * ArrayType.BYTES_PER_ELEMENT;
        if (storage.buffer !== 0 || (storage.byteStride && storage.byteStride !== bytes)) {
            throw new Error('打印件模型的顶点布局不正确');
        }
        return new ArrayType(buffer, binaryStart + (storage.byteOffset || 0) + (accessor.byteOffset || 0),
                             accessor.count * width);
    }

    function expand(values, indices) {
        const result = new Float32Array(indices.length * 3);
        for (let i = 0; i < indices.length; i++) {
            const from = indices[i] * 3;
            result[i * 3] = values[from];
            result[i * 3 + 1] = values[from + 1];
            result[i * 3 + 2] = values[from + 2];
        }
        return result;
    }

    return gltf.nodes.filter(node => node.mesh !== undefined).map(node => {
        const primitive = gltf.meshes[node.mesh].primitives[0];
        const parent = node.extras.parentJoint;
        if (!Object.hasOwn(joints, parent) || !node.extras.sourceObject) throw new Error('打印件缺少装配关系');
        const indices = attribute(primitive.indices, 1);
        const color = gltf.materials[primitive.material].pbrMetallicRoughness.baseColorFactor;
        return {
            name: node.name,
            cutout: node.extras.screenCutout,
            parent,
            joint: joints[parent],
            local: new Float32Array([1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1]),
            color: color.slice(0, 3),
            geo: {
                positions: expand(attribute(primitive.attributes.POSITION, 3), indices),
                normals: expand(attribute(primitive.attributes.NORMAL, 3), indices),
            },
        };
    });
}
