// Preview one synthetic JSON record without loading a database driver or persisting row values.
function convert(field,value,target) {
  const fail = () => { throw Error('Cannot safely convert field ' + field.source + ' using ' + field.transform); };
  if (value == null) return field.nullable ? null : fail();
  if (typeof value === 'number' && !Number.isSafeInteger(value) && field.transform !== 'floating_point') fail();
  if (typeof value === 'object' && !['json','stringify'].includes(field.transform)) fail();
  const text = typeof value === 'object' ? '' : String(value);
  switch (field.transform) {
    case 'integer64': {
      if (!/^-?\d+$/.test(text)) fail();
      const integer = BigInt(text);
      if (BigInt.asIntN(64,integer) !== integer) fail();
      return target === 'mongodb' ? {$numberLong:text} : text;
    }
    case 'decimal_string':
    case 'exact_decimal': {
      if (!/^-?\d+(\.\d+)?$/.test(text)) fail();
      const [whole,fraction=''] = text.replace(/^-/,'').split('.');
      const fixed = /\((\d+),(\d+)\)/.exec(field.type);
      if (fixed && (whole.replace(/^0+/,'').length > Number(fixed[1])-Number(fixed[2]) ||
          fraction.length > Number(fixed[2]))) fail();
      if (field.type === 'decimal') {
        if ((whole+fraction).replace(/^0+/,'').length > 34) fail();
        return {$numberDecimal:text};
      }
      return text;
    }
    case 'strict_boolean': {
      if (!/^(y|n|true|false|0|1)$/i.test(text)) fail();
      const flag = /^(y|true|1)$/i.test(text);
      return target === 'oracle' ? Number(flag) : flag;
    }
    case 'floating_point':
      return typeof value === 'number' && Number.isFinite(value) ? value : fail();
    case 'assume_utc':
      if (!/^\d{4}-\d\d-\d\d(?:T\d\d:\d\d:\d\d(?:\.\d{1,3})?)?$/.test(text)) fail();
      return convert({...field,transform:'utc_instant'},text+(text.length===10?'T00:00:00Z':'Z'),target);
    case 'utc_instant':
    case 'preserve_wall_time': {
      const zoned = /(?:Z|[+-]\d\d:\d\d)$/.test(text);
      if (zoned !== (field.transform === 'utc_instant') || !/^\d{4}-\d\d-\d\d(?:T\d\d:\d\d.*)?$/.test(text)
          || !Number.isFinite(Date.parse(text))) fail();
      const day = text.slice(0,10);
      if (new Date(day).toISOString().slice(0,10) !== day) fail();
      if (target !== 'mongodb') return text;
      if (!zoned || /\.\d{4}/.test(text)) fail();
      return {$date:new Date(text).toISOString()};
    }
    case 'stringify': return typeof value === 'object' ? JSON.stringify(value) : text;
    case 'json': return target === 'oracle' ? JSON.stringify(value) : value;
    case 'identifier':
      if (field.type === 'objectId') return /^[a-f0-9]{24}$/i.test(text) ? {$oid:text} : fail();
      return text;
    case 'preserve_text': {
      const max = /\((\d+)/.exec(field.type);
      if (typeof value !== 'string' || (max && [...value].length > Number(max[1]))) fail();
      if (target === 'oracle' && value === '') fail();
      return value;
    }
    default: return fail();
  }
}

function preview(plan,source,row) {
  const table = plan.tables.find(t=>t.source === source);
  if (!table || plan.status === 'BLOCK') throw Error('Select a mapped source table in an unblocked plan.');
  if (!row || typeof row !== 'object' || Array.isArray(row) ||
      Object.keys(row).some(k=>!table.fields.some(f=>f.source===k))) throw Error('Invalid row or unmapped fields.');
  return Object.fromEntries(table.fields.map(f=>[f.name,convert(f,Object.hasOwn(row,f.source) ? row[f.source] : null,plan.target)]));
}

module.exports = {preview};
