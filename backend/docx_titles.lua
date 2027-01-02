-- Pandoc moves Word's Title and Subtitle paragraphs into metadata, which
-- fragment writers omit. Repeated styles become blocks rather than inlines.
function Pandoc(doc)
  local function prepend(value, make_block)
    if pandoc.utils.type(value) == 'Blocks' then
      for i = #value, 1, -1 do
        doc.blocks:insert(1, make_block(value[i].content))
      end
    elseif value then
      doc.blocks:insert(1, make_block(value))
    end
  end

  prepend(doc.meta.subtitle, pandoc.Para)
  prepend(doc.meta.title, function(text) return pandoc.Header(1, text) end)
  return doc
end
